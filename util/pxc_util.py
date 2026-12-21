#!/usr/bin/env python3
""" Start a PXC cluster for manual testing and leave it running, or stop it.

    python3 util/pxc_util.py --start [--nodes N] [--my-extra="OPTIONS"] [-e] [-d]
    python3 util/pxc_util.py --stop

    The cluster uses the workdir and basedir from config.ini. qa_framework.py
    wipes that workdir and the tests kill mysqld processes using it, so stop
    the cluster (or use another workdir) before running tests.
"""
import argparse
import glob
import os
import subprocess
import sys
import time

cwd = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.normpath(os.path.join(cwd, '../'))
sys.path.insert(0, parent_dir)
from config import NODE, USER, WORKDIR
from util import pxc_startup, utility

DEFAULT_MY_EXTRA = '--max-connections=1500'
STOP_TIMEOUT = 120


def start_cluster(number_of_nodes: int, my_extra: str, encryption: bool, debug: str):
    cluster = pxc_startup.StartCluster(number_of_nodes, debug,
                                       is_wsrep_cluster=utility.is_wsrep_cluster_build(pxc_startup.BASEDIR))
    cluster.sanity_check()
    cluster.create_config('encryption' if encryption else 'none')
    cluster.initialize_cluster(encryption=encryption)
    # A node that starts but doesn't sync makes start_cluster() exit, and nothing
    # else here stops the nodes already started, so stop them on any way out.
    try:
        nodes = cluster.start_cluster(my_extra, terminate_on_startup_failure=False)
    except BaseException:
        cluster.kill_mysqld()
        raise
    if len(nodes) != number_of_nodes:
        cluster.kill_mysqld()
        print('Could not start the cluster; check the error logs in ' + os.path.join(WORKDIR, 'log'))
        sys.exit(1)
    print('Cluster is running. Connect with:')
    for node in nodes:
        print('\t' + pxc_startup.base_dir + '/bin/mysql --user=' + USER + ' --socket=' + node.get_socket())
    print('Stop it with: python3 ' + os.path.realpath(__file__) + ' --stop')


def running_node_confs(conf_files: list):
    """ The node config files that a running mysqld was started with. """
    processes = subprocess.run(['ps', '-eo', 'args'], capture_output=True, text=True).stdout
    return [conf for conf in conf_files if '--defaults-file=' + conf + ' ' in processes]


def stop_cluster(debug: str):
    conf_files = sorted(glob.glob(os.path.join(WORKDIR, 'conf', 'node[0-9]*.cnf')))
    running = running_node_confs(conf_files)
    if not running:
        print('No cluster nodes running in ' + WORKDIR)
        return
    mysqladmin = pxc_startup.base_dir + '/bin/mysqladmin'
    # One deadline for the whole stop, so a node that hangs in shutdown can't hold
    # off the kill below.
    deadline = time.time() + STOP_TIMEOUT
    # Shut down the last node first so node1, which bootstrapped the cluster, goes last.
    for conf in reversed(running):
        node_number = int(os.path.basename(conf)[len('node'):-len('.cnf')])
        socket = pxc_startup.node_socket(0, node_number)
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        print('Shutting down node' + str(node_number))
        try:
            subprocess.run([mysqladmin, '--user=' + USER, '--socket=' + socket, 'shutdown'],
                           capture_output=debug != 'YES', timeout=remaining)
        except subprocess.TimeoutExpired:
            print('Shutdown of node' + str(node_number) + ' did not return in time')
            break
    while running_node_confs(conf_files) and time.time() < deadline:
        time.sleep(1)
    if running_node_confs(conf_files):
        print('Some nodes did not stop within ' + str(STOP_TIMEOUT) + ' seconds; killing them')
        pxc_startup.StartCluster(len(conf_files), debug).kill_mysqld()
    print('Cluster stopped')


def main():
    parser = argparse.ArgumentParser(prog='pxc_util.py',
                                     description='Start a PXC cluster for manual testing, or stop it.')
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--start', action='store_true', help='Start the cluster and leave it running')
    action.add_argument('--stop', action='store_true', help='Stop the cluster started with --start')
    parser.add_argument('--nodes', type=int, default=int(NODE),
                        help='Number of nodes (default: node in config.ini, ' + NODE + ')')
    parser.add_argument('--my-extra', default=DEFAULT_MY_EXTRA,
                        help='Extra mysqld options for every node; attach them with "=", e.g. '
                             '--my-extra="--innodb-buffer-pool-size=128M" (default: "' + DEFAULT_MY_EXTRA + '")')
    parser.add_argument('-e', '--encryption-run', action='store_true',
                        help='Start the cluster with encryption options')
    parser.add_argument('-d', '--debug', action='store_true', help='Enable debug logging')
    args = parser.parse_args()
    debug = 'YES' if args.debug else 'NO'
    utility.Utility.check_python_version()

    if args.start:
        start_cluster(args.nodes, args.my_extra, args.encryption_run, debug)
    else:
        stop_cluster(debug)


if __name__ == '__main__':
    main()
