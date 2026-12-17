#!/usr/bin/env python3
import os
import random
import re
import shutil
import sys

cwd = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.normpath(os.path.join(cwd, '../../'))
sys.path.insert(0, parent_dir)
from base_test import *
from config import *
from util import pxc_startup, executesql
from util import sysbench_run
from util import utility

# Options for the server under test: the 5.7 list for 5.7, otherwise the 8.0
# list (the newest there is; it is also used for 8.4 and later).
if int(version) < int("080000"):
    conf_file = parent_dir + '/conf/mysql_options_pxc57.txt'
else:
    conf_file = parent_dir + '/conf/mysql_options_pxc80.txt'
random_mysql_error_dir = workdir + '/random_mysql_error'
# Number of options to test per run
number_of_options = 6


class RandomMySQLDOptionQA(BaseTest):
    def __init__(self):
        super().__init__(my_extra='--max-connections=1500')

    def data_load(self):
        # Sysbench data load
        sysbench = sysbench_run.SysbenchRun(self.node1, debug, workdir)
        sysbench.test_sanity_check(db)
        sysbench.test_sysbench_load(db, 10, 10, SYSBENCH_NORMAL_TABLE_SIZE)

        # Add prepared statement SQLs
        self.node1.execute_queries_from_file(parent_dir + '/util/prepared_statements.sql')

        # Random data load
        if os.path.isfile(parent_dir + '/util/executesql.py'):
            execute_sql = executesql.GenerateSQL(self.node1, db, 1000)
            execute_sql.create_table()


def parse_option_line(line: str):
    """ Turn an options-file line into {option: value}. A line can hold
        several space-separated options (e.g. "gtid-mode=ON
        enforce-gtid-consistency=ON"); a value may itself contain '='.
        An option without a value maps to None.
    """
    settings = {}
    for token in line.split():
        if '=' in token:
            option, opt_value = token.split('=', 1)
            settings[option] = opt_value
        else:
            settings[token] = None
    return settings


utility.test_header("PXC Random mysqld options test")
with open(conf_file) as mysql_options:
    option_lines = [line.strip() for line in mysql_options
                    if line.strip() and not line.lstrip().startswith('#')]
# RANDOM_MYSQLD_OPTION_SEED reruns the same sample.
seed = int(os.environ.get('RANDOM_MYSQLD_OPTION_SEED', random.randrange(1 << 32)))
print("Random mysqld option seed: " + str(seed) + " (set RANDOM_MYSQLD_OPTION_SEED to rerun this sample)")
sample = random.Random(seed).sample(option_lines, min(number_of_options, len(option_lines)))

if os.path.exists(random_mysql_error_dir):
    shutil.rmtree(random_mysql_error_dir)
os.mkdir(random_mysql_error_dir)

failed_options = []
for mysql_option in sample:
    print("Testing mysqld option(s): " + mysql_option)
    random_mysql_option_qa = RandomMySQLDOptionQA()
    # Start PXC cluster for random mysqld options QA. Same worker as start_pxc(),
    # so the sanity check and the cleanup below act on this worker's nodes.
    server_startup = pxc_startup.StartCluster(random_mysql_option_qa.get_number_of_nodes(), debug,
                                              worker_id=worker_id)
    server_startup.sanity_check()
    custom_conf_settings = parse_option_line(mysql_option)
    random_mysql_option_qa.start_pxc(custom_conf_settings=custom_conf_settings, terminate_on_startup_failure=False)

    if len(random_mysql_option_qa.pxc_nodes) != random_mysql_option_qa.get_number_of_nodes():
        # Keep this option's logs; the directory name is the option line made
        # safe for the filesystem.
        opt_dir = random_mysql_error_dir + '/' + re.sub(r'[^A-Za-z0-9._=-]+', '_', mysql_option)
        shutil.copytree(workdir + '/log', opt_dir, dirs_exist_ok=True)
        print("Cluster did not start with mysqld option(s) " + mysql_option + ", logs saved in " + opt_dir)
        failed_options.append(mysql_option)
        # start_pxc doesn't return the nodes that did start; stop them.
        server_startup.kill_mysqld()
        continue
    random_mysql_option_qa.data_load()
    random_mysql_option_qa.shutdown_nodes()

print("Tested " + str(len(sample)) + " mysqld option(s), " + str(len(failed_options))
      + " did not start: " + (', '.join(failed_options) if failed_options else 'none'))
