#!/usr/bin/env python3
import os
import sys
import argparse
import time

cwd = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.normpath(os.path.join(cwd, '../../'))
sys.path.insert(0, parent_dir)
from base_test import *
from config import *
from util import sysbench_run
from util import utility
from util import table_checksum

# The 128-table load (12.8M rows, 128 threads) runs at about 2,500 rows/s on the shared QA
# host, held back by Galera flow control, and slows as it goes: it did not finish within
# the default 120 min sysbench limit (Dec 15). Allow it twice that.
SYSBENCH_LOAD_TEST_TIMEOUT = 240 * 60


class SysbenchLoadTest(BaseTest):
    def __init__(self, number_of_nodes: int = None):
        my_extra = "--max-connections=1500 --innodb_buffer_pool_size=2G"
        if int(version) < int("090000"):
            my_extra = my_extra + " --innodb_log_file_size=1G"
        else:
            my_extra = my_extra + " --innodb_redo_log_capacity=2G"
        super().__init__(my_extra=my_extra, wsrep_provider_options='pc.wait_prim_timeout=PT60S;')

    def sysbench_run(self, nodes: list[DbConnection]):
        # Sysbench load test
        threads = [32, 128]  # 64, 128, 256, 1024
        if int(version) < int("080000"):
            checksum = table_checksum.TableChecksum(nodes[0], workdir, pt_basedir, debug)
            checksum.sanity_check(nodes)
        for thread in threads:
            sysbench = sysbench_run.SysbenchRun(nodes[0], debug, workdir)
            if thread == 32:
                sysbench.test_sanity_check(db)
            sysbench.test_sysbench_cleanup(db, thread, thread, SYSBENCH_LOAD_TEST_TABLE_SIZE)
            sysbench.test_sysbench_load(db, thread, thread, SYSBENCH_LOAD_TEST_TABLE_SIZE,
                                        timeout=SYSBENCH_LOAD_TEST_TIMEOUT)
            # A single PS server has nothing to compare with.
            if len(nodes) > 1:
                # Waits until every node has applied the same write sets: a fixed sleep let
                # CHECKSUM TABLE race with a node still applying (1213 Deadlock).
                utility_cmd.check_cluster_consistency(nodes, [db])


utility.test_header("PXC sysbench load test")
sysbench_loadtest = SysbenchLoadTest()
if SERVER == "pxc":
    sysbench_loadtest.start_pxc()
    sysbench_loadtest.sysbench_run(sysbench_loadtest.pxc_nodes)
    sysbench_loadtest.shutdown_nodes()
elif SERVER == "ps":
    sysbench_loadtest.set_number_of_nodes(1)
    sysbench_loadtest.start_ps()
    sysbench_loadtest.sysbench_run(sysbench_loadtest.ps_nodes)
    sysbench_loadtest.shutdown_nodes(sysbench_loadtest.ps_nodes)
