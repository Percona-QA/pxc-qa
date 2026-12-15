#!/usr/bin/env python3
import os
import sys
import itertools
import threading

cwd = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.normpath(os.path.join(cwd, '../../'))
sys.path.insert(0, parent_dir)
from base_test import *
from config import *
from util import sysbench_run
from util import utility
from util import table_checksum


class StreamingReplication(BaseTest):
    def __init__(self):
        my_extra = "--innodb_buffer_pool_size=2G"
        if int(version) < int("090000"):
            my_extra = my_extra + " --innodb_log_file_size=1G"
        else:
            my_extra = my_extra + " --innodb_redo_log_capacity=2G"
        super().__init__(my_extra=my_extra)

    def sysbench_run(self):
        # Sysbench data load
        if int(version) < int("080000"):
            checksum = table_checksum.TableChecksum(self.node1, workdir, pt_basedir, debug)
            checksum.sanity_check(self.pxc_nodes)

        sysbench = sysbench_run.SysbenchRun(self.node1, debug, workdir)
        sysbench.test_sanity_check(db)
        sysbench.test_sysbench_load(db, SYSBENCH_TABLE_COUNT, SYSBENCH_THREADS, SYSBENCH_LOAD_TEST_TABLE_SIZE)

    def call_sr_procedure(self, proc_args: list[str]):
        """ Run the SR procedure on node1 and return the most fragments of
            its transaction seen in node2's streaming log while it ran.
            Without streaming replication the transaction replicates only at
            commit and node2 never stores a fragment.
        """
        proc_errors = []

        def run_procedure():
            try:
                self.node1.call_proc(db + '.sr_procedure', proc_args, innodb_lock_wait_timeout=180)
            except Exception as proc_error:
                proc_errors.append(proc_error)

        proc_thread = threading.Thread(target=run_procedure)
        proc_thread.start()
        max_fragments = 0
        while proc_thread.is_alive():
            fragments = int(self.node2.execute_get_value("select count(*) from mysql.wsrep_streaming_log"))
            max_fragments = max(max_fragments, fragments)
            time.sleep(0.2)
        proc_thread.join()
        if proc_errors:
            raise proc_errors[0]
        return max_fragments

    def streaming_replication_qa(self):
        # Streaming Replication QA
        # Create data insert procedure
        if debug == 'YES':
            print("Creating streaming replication data insert procedure from " + cwd + '/sr_procedure.sql')
        self.node1.execute("DROP PROCEDURE IF EXISTS test.sr_procedure")
        self.node1.execute_query_from_file(cwd + '/sr_procedure.sql')

        wsrep_trx_fragment_unit = ['bytes', 'rows', 'statements']
        wsrep_trx_fragment_size = [128]  # 1, 2, 4, 8, 16, 64, 128, 256, 512, 1024
        row_count = [100000]  # 100, 1000, 10000
        for trx_fragment_unit, trx_fragment_size, rows in \
                itertools.product(wsrep_trx_fragment_unit, wsrep_trx_fragment_size, row_count):
            if debug == 'YES':
                print("call " + db + ".sr_procedure")
            proc_args = [str(rows), trx_fragment_unit, str(trx_fragment_size)]
            max_fragments = self.call_sr_procedure(proc_args)

            sr_combination = "DML row count " + proc_args[0] + ", fragment_unit : " + \
                             proc_args[1] + ", fragment_size : " + proc_args[2]
            utility_cmd.check_testcase(0, "SR testcase( " + sr_combination + " )")
            print("Most SR fragments seen on node2: " + str(max_fragments))
            utility_cmd.check_testcase(0 if max_fragments > 0 else 1,
                                       "Transaction replicated in fragments( " + sr_combination + " )")
            if trx_fragment_unit == 'bytes':
                delete_rows = "delete from " + db + ".sbtest1 limit " + str(rows)
                self.node1.execute(delete_rows)
            utility_cmd.check_cluster_consistency(self.pxc_nodes, [db])


utility.test_header("PXC Streaming Replication test")
streaming_replication = StreamingReplication()
streaming_replication.start_pxc()
streaming_replication.sysbench_run()
streaming_replication.streaming_replication_qa()
streaming_replication.shutdown_nodes()
