#!/usr/bin/env python3
# Created by Ramesh Sivaraman, Percona LLC.
# QA framework will help us to test Percona XtraDB Cluster and Percona Server.

import os
import argparse
import concurrent.futures
import itertools
import queue
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time

# Checked before importing the framework, which needs Python 3.9.
if sys.version_info < (3, 9):
    print("\nError! You should use python 3.9 or greater\n")
    exit(1)

from config import *

workdir = WORKDIR

SUITES = ['sysbench_run', 'loadtest', 'replication', 'correctness', 'ssl', 'upgrade',
          'random_qa', 'galera_sr']

EXCLUDED_DEFAULT_SUITES = {'loadtest', 'random_qa', 'upgrade'}
DEFAULT_SUITES = [suite for suite in SUITES if suite not in EXCLUDED_DEFAULT_SUITES]
GLOBAL_MANIFEST_AND_CONFIG_TESTS = ['encryption_qa.py']

# A test that runs longer than this is killed, so one hung test can't stall the
# whole run. encryption_qa can take about 9 hours on a busy host, pxc_upgrade and
# sysbench_load_test about 4.
DEFAULT_TEST_TIMEOUT_MINUTES = 720
# Time a timed-out test gets after SIGTERM to shut its nodes down before it and
# everything it started are killed.
TEST_TERMINATE_GRACE = 120
TEST_TIMEOUT_EXIT_CODE = 124
TEST_INTERRUPTED_EXIT_CODE = 130
# Every test runs with this environment variable set to a tag unique to that run.
# Processes the test starts inherit it, including mysqld, which runs in its own
# session, so the tag finds whatever the test left behind.
TEST_TAG_ENV = 'PXC_QA_TEST_TAG'
_test_tag_counter = itertools.count(1)
# The tests running now ({tag: process}), so an interrupted run can stop them.
# A test is launched and registered, and a stop is requested, under the same
# lock: a test either starts before stop_active_tests() takes its snapshot (and
# is in it), or sees the stop and doesn't start.
_active_tests = {}
_active_tests_lock = threading.Lock()
_stop_requested = threading.Event()

# Serializes the stdout+file write pair so concurrent workers can't interleave
# a single message across the console and the results file.
_output_lock = threading.Lock()


def log_output(message, tc_output, flush=True):
    with _output_lock:
        print(message, flush=flush)
        print(message, file=tc_output, flush=flush)


def parse_csv_values(value):
    if not value:
        return []
    return [item.strip() for item in value.split(',') if item.strip()]


def validate_suite(scriptdir, suite):
    if suite not in SUITES:
        print('Suite ' + suite + ' is not valid. Valid suites: ' + ', '.join(SUITES))
        exit(1)
    if not os.path.exists(scriptdir + '/suite/' + suite):
        print('Suite ' + suite + '(' + scriptdir + '/suite/' + suite + ') does not exist')
        exit(1)


def get_qualified_test(test):
    for suite in SUITES:
        suite_prefix = suite + '.'
        if test.startswith(suite_prefix):
            test_file_name = test[len(suite_prefix):]
            if test_file_name.endswith('.py'):
                return suite, test_file_name
    return None, os.path.basename(test)


def get_disabled_tests(scriptdir):
    disabled_file = scriptdir + '/disabled.list'
    disabled_qualified = set()
    disabled_any_suite = set()
    if not os.path.isfile(disabled_file):
        return disabled_qualified, disabled_any_suite
    with open(disabled_file, 'r') as handle:
        for line in handle:
            entry = line.strip()
            if not entry or entry.startswith('#'):
                continue
            if not entry.endswith('.py'):
                continue
            test_suite, test_file_name = get_qualified_test(entry)
            if test_suite:
                disabled_qualified.add((test_suite, test_file_name))
            else:
                disabled_any_suite.add(test_file_name)
    return disabled_qualified, disabled_any_suite


def filter_disabled_tests(test_runs, disabled_tests, tc_output):
    disabled_qualified, disabled_any_suite = disabled_tests
    if not disabled_qualified and not disabled_any_suite:
        return test_runs
    filtered_test_runs = []
    for test_run in test_runs:
        test_name = os.path.basename(test_run[0])
        suite_name = test_run[1]
        if test_name in disabled_any_suite or (suite_name, test_name) in disabled_qualified:
            message = 'Skipping disabled test ' + suite_name + '.' + test_name
            log_output(message, tc_output)
            continue
        filtered_test_runs.append(test_run)
    log_output("", tc_output)
    return filtered_test_runs


def is_global_manifest_and_config_test(test_run):
    return os.path.basename(test_run[0]) in GLOBAL_MANIFEST_AND_CONFIG_TESTS


def split_global_manifest_and_config_tests(test_runs, tc_output):
    """ GLOBAL_MANIFEST_AND_CONFIG_TESTS write the keyring manifest/config files in the
        shared basedir, which every other test's mysqld would load. They are split off
        to run last, one at a time, after all other tests have finished.
    """
    regular_runs = [test_run for test_run in test_runs if not is_global_manifest_and_config_test(test_run)]
    deferred_runs = [test_run for test_run in test_runs if is_global_manifest_and_config_test(test_run)]
    if deferred_runs and regular_runs:
        for test_run in deferred_runs:
            message = ('Running ' + test_run[1] + '.' + os.path.basename(test_run[0]) +
                       ' last and alone - it changes the global keyring files in basedir')
            log_output(message, tc_output)
        log_output("", tc_output)
    return regular_runs, deferred_runs


def find_test_runs(scriptdir, tests, suites, tc_output):
    test_runs = []
    search_suites = suites
    if len(search_suites) == 0:
        search_suites = SUITES
    log_output("#" * 80, tc_output)
    for test in tests:
        test_suite, test_file_name = get_qualified_test(test)
        if test_suite:
            validate_suite(scriptdir, test_suite)
            test_file = scriptdir + '/suite/' + test_suite + '/' + test_file_name
            if not os.path.isfile(test_file):
                print(test + ' does not exist')
                exit(1)
            log_output("Adding test " + test_file, tc_output)
            test_runs.append((test_file, test_suite))
            continue

        test_found = False
        for suite in search_suites:
            test_file = scriptdir + '/suite/' + suite + '/' + test_file_name
            if os.path.isfile(test_file):
                log_output("Adding test " + test_file, tc_output)
                test_runs.append((test_file, suite))
                test_found = True
        if not test_found:
            print(test_file_name + ' does not exist in specified suites')
            exit(1)
    log_output("", tc_output)
    return test_runs


def add_suite_test_runs(scriptdir, suites, tc_output, debug):
    test_runs = []
    log_output("#" * 80, tc_output)
    for suite in suites:
        log_output("Adding tests from " + suite + " suite", tc_output)
        for file in sorted(os.listdir(scriptdir + '/suite/' + suite)):
            if file.endswith(".py"):
                if debug:
                    log_output("Adding test " + scriptdir + '/suite/' + suite + '/' + file, tc_output)
                test_runs.append((scriptdir + '/suite/' + suite + '/' + file, suite))
        log_output("", tc_output)
    return test_runs

def make_workdir(number_of_workers=0):
    if os.path.exists(workdir):
        print('Work directory ' + workdir + ' already exists, removing it')
        shutil.rmtree(workdir, ignore_errors=True)
    print('Creating work directory ' + workdir)
    os.makedirs(workdir)
    if number_of_workers > 0:
        for worker_id in range(1, number_of_workers + 1):
            worker_dir = get_worker_thread_dir(worker_id)
            os.makedirs(worker_dir)
            os.makedirs(worker_dir + '/log')
            os.makedirs(worker_dir + '/conf')
            os.makedirs(worker_dir + '/failed_logs')
            os.makedirs(worker_dir + '/log' + '/tests_log')
    else:
        os.makedirs(workdir + '/log')
        os.makedirs(workdir + '/conf')
        os.makedirs(workdir + '/failed_logs')
        os.makedirs(workdir + '/log' + '/tests_log')

def get_worker_thread_dir(worker_id=0):
    if worker_id > 0:
        return workdir + '/w' + str(worker_id)
    return workdir


def find_tagged_processes(tag):
    """ PIDs of the processes whose environment carries this test tag. """
    entry = (TEST_TAG_ENV + '=' + tag).encode() + b'\0'
    pids = []
    if not os.path.isdir('/proc'):
        return pids
    for pid in os.listdir('/proc'):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open('/proc/' + pid + '/environ', 'rb') as environ_file:
                environ = environ_file.read()
        except OSError:
            continue
        if environ.startswith(entry) or b'\0' + entry in environ:
            pids.append(int(pid))
    return pids


def kill_tagged_processes(tag, sig=signal.SIGKILL):
    pids = find_tagged_processes(tag)
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass
    return pids


def stop_tests(tests):
    """ Stop tests, given as (tag, process) pairs: SIGTERM each test process so its
        exit handlers can shut its nodes down and restore shared files, give them
        TEST_TERMINATE_GRACE seconds together, then SIGKILL the tests and anything
        still carrying their tags. A second interrupt skips the rest of the grace.
    """
    try:
        for _, process in tests:
            if process.poll() is None:
                process.terminate()
        deadline = time.time() + TEST_TERMINATE_GRACE
        for _, process in tests:
            try:
                process.wait(timeout=max(0, deadline - time.time()))
            except subprocess.TimeoutExpired:
                pass
    finally:
        for tag, process in tests:
            if process.poll() is None:
                process.kill()
            kill_tagged_processes(tag)


def stop_active_tests():
    """ Stop every running test and what it started, and keep new ones from
        starting; used when the run is interrupted.
    """
    with _active_tests_lock:
        _stop_requested.set()
        tests = list(_active_tests.items())
    stop_tests(tests)


def run_test(test_file, suite_name, encryption, tc_output, debug, worker_id=0, timeout=None):
    cmd = [sys.executable, test_file]
    if encryption:
        cmd.append('-e')
    if debug:
        cmd.append('-d')
    if worker_id > 0:
        cmd.append('-' + str(worker_id))
    test_name = suite_name + '.' + os.path.basename(test_file)
    if debug:
        log_output("Running test : " + ' '.join(cmd), tc_output)
    tag = str(os.getpid()) + '-' + str(worker_id) + '-' + str(next(_test_tag_counter))
    env = dict(os.environ)
    env[TEST_TAG_ENV] = tag
    clear_previous_test_logs(get_worker_thread_dir(worker_id))
    start_time = time.time()
    with _active_tests_lock:
        if _stop_requested.is_set():
            return None
        process = subprocess.Popen(cmd, env=env, start_new_session=True)
        _active_tests[tag] = process
    try:
        try:
            result = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            log_output('Test ' + test_name + ' timed out after ' + format_duration(timeout) +
                       ', stopping it', tc_output)
            stop_tests([(tag, process)])
            result = TEST_TIMEOUT_EXIT_CODE
        except KeyboardInterrupt:
            # The test runs in its own session and didn't get the Ctrl-C.
            stop_tests([(tag, process)])
            raise
        if _stop_requested.is_set():
            # stop_active_tests() stopped it.
            result = TEST_INTERRUPTED_EXIT_CODE
        # Anything still carrying the tag was left behind: nodes from a failed
        # start, or nodes of a test that was killed before its exit handlers ran.
        leftovers = kill_tagged_processes(tag)
        if leftovers:
            log_output('Killed ' + str(len(leftovers)) + ' process(es) left running by ' + test_name +
                       ': ' + ' '.join(str(pid) for pid in leftovers), tc_output)
    finally:
        with _active_tests_lock:
            _active_tests.pop(tag, None)
    duration = time.time() - start_time
    return worker_id, suite_name, os.path.basename(test_file), result, duration


def clear_previous_test_logs(workdir):
    """ Empty the worker's log/ before a test starts, so it holds only that test's
        logs. A failed test's logs were archived to failed_logs/ when it finished;
        tests_log/, which holds every test's own log, is kept.
    """
    log_dir = workdir + '/log'
    for entry in os.listdir(log_dir):
        if entry == 'tests_log':
            continue
        path = os.path.join(log_dir, entry)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass


def run_worker_tests(worker_id, test_queue, encryption, debug, tc_output, output_lock, timeout=None):
    worker_failed = False
    while not _stop_requested.is_set():
        try:
            test_run = test_queue.get_nowait()
        except queue.Empty:
            break
        try:
            result = run_test(test_run[0], test_run[1], encryption, tc_output, debug, worker_id, timeout)
            if result is None:
                break
            with output_lock:
                worker_failed = handle_test_result(tc_output, *result) or worker_failed
        finally:
            test_queue.task_done()
    return worker_failed


def format_duration(duration):
    total_seconds = int(round(duration))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}'


def handle_test_result(tc_output, worker_id, suite_name, file, result, duration=0):
    worker = ''
    if worker_id > 0:
        worker = 'w' + str(worker_id) + ' '
    test_name = f'{suite_name}.{file}'
    elapsed = format_duration(duration) + ' '
    if result == 0:
        output = 'Test ' + f'{test_name:60}' + worker + elapsed + '[Pass]'
    elif result == SKIP_TEST_EXIT_CODE:
        output = 'Test ' + f'{test_name:60}' + worker + elapsed + '[Skipped]'
    elif result == TEST_TIMEOUT_EXIT_CODE:
        output = 'Test ' + f'{test_name:60}' + worker + elapsed + '[Fail - timeout]'
    elif result == TEST_INTERRUPTED_EXIT_CODE:
        output = 'Test ' + f'{test_name:60}' + worker + elapsed + '[Interrupted]'
    else:
        output = 'Test ' + f'{test_name:60}' + worker + elapsed + '[Fail]'
    log_output(output, tc_output)
    if result != 0 and result != SKIP_TEST_EXIT_CODE:
        workdir = get_worker_thread_dir(worker_id)
        print_failed_test_log(tc_output, workdir, file)
        archive_failed_test_logs(workdir, suite_name, file)
    return result != 0 and result != SKIP_TEST_EXIT_CODE


def archive_failed_test_logs(workdir, suite_name, file):
    """ Archive the logs of a failed test: log/, which the runner emptied before the
        test started, and of tests_log/ only the test's own log.
    """
    log_dir = workdir + '/log'
    tests_log_dir = log_dir + '/tests_log'
    own_test_log = tests_log_dir + '/' + os.path.splitext(file)[0] + '.log'
    archive = workdir + '/failed_logs/' + suite_name + '_' + file + '.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        for root, dirs, files in os.walk(log_dir):
            dirs.sort()
            for name in sorted(files):
                path = os.path.join(root, name)
                if os.path.dirname(path) == tests_log_dir and path != own_test_log:
                    continue
                tar.add(path, arcname=os.path.relpath(path, workdir))


def print_failed_test_log(tc_output, workdir, file, num_lines=10):
    test_log_file = workdir + '/log' + '/tests_log/' + os.path.splitext(file)[0] + '.log'
    header = 'Test results at the time of failure:'
    if not os.path.isfile(test_log_file):
        message = 'Failed test log file not found: ' + test_log_file
        log_output(message, tc_output)
        return
    from collections import deque
    with open(test_log_file, 'r', errors='replace') as log_file:
        last_lines = list(deque(log_file, maxlen=num_lines))
    log_output(header, tc_output)
    for line in last_lines:
        log_output(line.rstrip('\n'), tc_output)
    log_output("Check the log file for more details: " + test_log_file, tc_output)


def main():
    """ This function will help us to run PS/PXC QA scripts.
        We can initiate complete test suite or individual
        testcase using this function.
    """
    tc_output_file = 'test_run_results.out'
    tc_output = open(tc_output_file, 'w')
    scriptdir = os.path.dirname(os.path.realpath(__file__))
    parser = argparse.ArgumentParser(prog='QA Framework', usage='%(prog)s [options]')
    parser.add_argument('-t', '--tests', '--test', default='', dest='tests',
                        help='Specify comma-separated test file names or suite.test_file.py names')
    parser.add_argument('-s', '-S', '--suites', '--suite', default='', dest='suites',
                        help='Specify comma-separated suite names (default: all suites except '
                             + ', '.join(sorted(EXCLUDED_DEFAULT_SUITES)) + ' when -t is not used)')
    parser.add_argument('-e', '--encryption-run', action='store_true',
                        help='This option will enable encryption options')
    parser.add_argument('-d', '--debug', action='store_true',
                        help='This option will enable debug logging')
    parser.add_argument('-w', '--number-of-workers', type=int, default=0,
                        help='Specify number of workers to run the test suite in parallel')
    parser.add_argument('--test-timeout', type=int, default=DEFAULT_TEST_TIMEOUT_MINUTES,
                        help='Kill a test that runs longer than this many minutes (default: '
                             + str(DEFAULT_TEST_TIMEOUT_MINUTES) + ', 0 = no limit)')
    args = parser.parse_args()
    test_timeout = args.test_timeout * 60 if args.test_timeout > 0 else None
    # Stop running tests and their servers when the run itself is stopped
    # (Ctrl-C, or SIGTERM from a CI job abort).
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    encryption = args.encryption_run
    debug = args.debug
    tests = parse_csv_values(args.tests)
    suites = parse_csv_values(args.suites)
    number_of_workers = args.number_of_workers
    if encryption and number_of_workers > 0:
        message = ('WARNING: -e/--encryption-run and -w/--number-of-workers were both given, but '
                   'encryption-mode tests share global keyring manifest/config files in basedir that '
                   'parallel workers would race on; ignoring -w and running sequentially instead.')
        log_output(message, tc_output)
        log_output("", tc_output)
        number_of_workers = 0
    test_runs = []
    for suite in suites:
        validate_suite(scriptdir, suite)

    if len(tests) == 0:
        if len(suites) == 0:
            suites = DEFAULT_SUITES
            log_output('Running default suites: ' + ', '.join(suites), tc_output)
        test_runs.extend(add_suite_test_runs(scriptdir, suites, tc_output, debug))
    else:
        test_runs.extend(find_test_runs(scriptdir, tests, suites, tc_output))

    test_runs = filter_disabled_tests(test_runs, get_disabled_tests(scriptdir), tc_output)
    regular_runs, deferred_runs = split_global_manifest_and_config_tests(test_runs, tc_output)

    if len(test_runs) != 0:
        make_workdir(number_of_workers)
    else:
        print('Either no test passed to run or no test found in specified suites to run')
        tc_output.close()
        sys.exit(1)

    log_output("#" * 80 + "\n", tc_output)

    any_failed = False
    try:
        if number_of_workers > 0:
            test_queue = queue.Queue()
            for test_run in regular_runs:
                test_queue.put(test_run)
            output_lock = threading.Lock()
            with concurrent.futures.ThreadPoolExecutor(max_workers=number_of_workers) as executor:
                futures = [executor.submit(run_worker_tests, worker_id, test_queue, encryption, debug,
                                           tc_output, output_lock, test_timeout)
                           for worker_id in range(1, number_of_workers + 1)]
                try:
                    for future in concurrent.futures.as_completed(futures):
                        any_failed = future.result() or any_failed
                except KeyboardInterrupt:
                    # Stop the running tests first, or the executor waits for them on exit.
                    stop_active_tests()
                    raise
        else:
            for test_run in regular_runs:
                any_failed = handle_test_result(tc_output, *run_test(test_run[0], test_run[1], encryption,
                                                                     tc_output, debug,
                                                                     timeout=test_timeout)) or any_failed

        # Everything else has finished; the worker dirs still exist, so reuse w1 in parallel mode.
        deferred_worker_id = 1 if number_of_workers > 0 else 0
        for test_run in deferred_runs:
            any_failed = handle_test_result(tc_output, *run_test(test_run[0], test_run[1], encryption, tc_output,
                                                                 debug, deferred_worker_id,
                                                                 test_timeout)) or any_failed
    except KeyboardInterrupt:
        stop_active_tests()
        log_output('Test run interrupted; stopped the running tests', tc_output)
        tc_output.close()
        sys.exit(130)

    tc_output.close()
    if os.path.isdir(workdir):
        shutil.copy(tc_output_file, workdir)
    if any_failed:
        print('Some of the tests failed in the test run, please check the log file for more details')
        sys.exit(1)
    else:
        print('All tests passed in the test run')
        sys.exit(0)

if __name__ == "__main__":
    main()
