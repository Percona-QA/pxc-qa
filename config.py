import configparser
import os
import sys

# Reading initial configuration. config.ini lives next to this file, so the
# framework and the tests can be run from any directory.
CONFIG_FILE = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'config.ini')
config = configparser.ConfigParser()
if not config.read(CONFIG_FILE):
    sys.exit('Could not read the configuration file ' + CONFIG_FILE)

WORKDIR = config['config']['workdir']
BASEDIR = config['config']['basedir']
SERVER = config['config']['server']
NODE = config['config']['node']
USER = config['config']['user']
PT_BASEDIR = config['config']['pt_basedir']
PSTRESS_BIN = config['config']['pstress_bin']
PSTRESS_GRAMMAR_FILE = config['config']['pstress_grammar_file']
SYSBENCH_DIR = config['sysbench']['sysbench_dir']
SYSBENCH_USER = config['sysbench']['sysbench_user']
SYSBENCH_PASS = config['sysbench']['sysbench_pass']
SYSBENCH_DB = config['sysbench']['sysbench_db']
SYSBENCH_TABLE_COUNT = config['sysbench']['sysbench_table_count']
SYSBENCH_THREADS = config['sysbench']['sysbench_threads']
SYSBENCH_NORMAL_TABLE_SIZE = config['sysbench']['sysbench_normal_table_size']
SYSBENCH_RUN_TIME = config['sysbench']['sysbench_run_time']
SYSBENCH_LOAD_TEST_TABLE_SIZE = config['sysbench']['sysbench_load_test_table_size']
SYSBENCH_RANDOM_LOAD_TABLE_SIZE = config['sysbench']['sysbench_random_load_table_size']
SYSBENCH_RANDOM_LOAD_RUN_TIME = config['sysbench']['sysbench_random_load_run_time']
SYSBENCH_OLTP_TEST_TABLE_SIZE = config['sysbench']['sysbench_oltp_test_table_size']
SYSBENCH_READ_QA_TABLE_SIZE = config['sysbench']['sysbench_read_qa_table_size']
SYSBENCH_CUSTOMIZED_DATALOAD_TABLE_SIZE = config['sysbench']['sysbench_customized_dataload_table_size']
RQG_DIR = config['config']['randgen_dir']
PXC_LOWER_BASE = config['upgrade']['pxc_lower_base']
PXC_UPPER_BASE = config['upgrade']['pxc_upper_base']

# Exit code a test uses to report that it was intentionally skipped
# (e.g. a scenario that doesn't apply to the current server build),
# as opposed to passing (0) or failing (any other non-zero code).
SKIP_TEST_EXIT_CODE = 77
