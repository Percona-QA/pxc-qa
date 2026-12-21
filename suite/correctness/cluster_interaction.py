#!/usr/bin/env python3
import os
import sys

cwd = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.normpath(os.path.join(cwd, '../../'))
sys.path.insert(0, parent_dir)
from config import *
from util import sysbench_run
from util import utility
from base_test import *


def run_query(query):
    query_status = os.system(query)
    if int(query_status) != 0:
        print("ERROR! Query execution failed: " + query)
        return 1
    return 0


class ClusterInteraction(BaseTest):
    def __init__(self):
        # Large enough gcache that node3 can catch up on the writes it missed by IST, not SST.
        super().__init__(wsrep_provider_options='gcache.size=512M;')

    def sysbench_run(self, db, background_run=False):
        # Sysbench dataload for cluster interaction test
        sysbench = sysbench_run.SysbenchRun(self.node1, debug, workdir)
        sysbench.test_sanity_check(db)
        sysbench.test_sysbench_load(db, SYSBENCH_TABLE_COUNT, SYSBENCH_THREADS, SYSBENCH_NORMAL_TABLE_SIZE)
        if encryption:
            sysbench.encrypt_sysbench_tables(db)
        if background_run:
            sysbench.test_sysbench_oltp_read_write(db, SYSBENCH_TABLE_COUNT, SYSBENCH_TABLE_COUNT,
                                                   SYSBENCH_NORMAL_TABLE_SIZE, SYSBENCH_RUN_TIME, background_run)

    @staticmethod
    def check_ist_used(node: DbConnection):
        """ Fail unless node's error log, from its last mysqld start on, shows
            it caught up by IST and not by SST. The whole log is read because
            a restart may truncate it (startup uses '> err_log') or append to
            it, so an offset taken before the restart can't be trusted.
        """
        with open(node.get_error_log(), errors='replace') as err_log:
            log_lines = err_log.read().splitlines()
        starts = [i for i, line in enumerate(log_lines) if 'starting as process' in line]
        if starts:
            log_lines = log_lines[starts[-1]:]
        ist_lines = [line for line in log_lines if 'IST received' in line or 'Receiving IST' in line]
        sst_lines = [line for line in log_lines if 'Proceeding with SST' in line]
        for line in ist_lines + sst_lines:
            print("\t" + line)
        if not ist_lines:
            print("No IST found in " + node.get_error_log() + " for the node" + str(node.get_node_number()) +
                  " restart")
        utility_cmd.check_testcase(0 if ist_lines and not sst_lines else 1,
                                   "Node" + str(node.get_node_number()) + " rejoined by IST, not SST")

    @staticmethod
    def flow_control_counter(node: DbConnection, status_name: str):
        return int(node.execute_get_row("show global status like '" + status_name + "'")[1])

    def cluster_interaction_qa(self):
        """ This method will help us to test cluster
            interaction using following test methods.
            1) Flow control
            2) IST
            3) Node joining
        """
        self.sysbench_run(db, True)
        sysbench_pid = utility.sysbench_pid(self.node1)
        if int(version) > int("050700"):
            utility_cmd.check_testcase(0, "Initiating flow control test")
            # Lock a table on node2, which has no local writers: FLUSH TABLE ... WITH READ LOCK
            # pauses its provider, its applier stalls and its recv queue makes it send flow
            # control to node1. Locking node1 instead deadlocks - the FLUSH waits for sysbench's
            # node1 transactions, which can't commit while node1's provider is paused - and a
            # connection lost in that state leaves the provider paused for the rest of the test.
            self.node2.execute("set global pxc_strict_mode=DISABLED")
            fc_sent_before = self.flow_control_counter(self.node2, 'wsrep_flow_control_sent')
            fc_recv_before = self.flow_control_counter(self.node1, 'wsrep_flow_control_recv')
            queries = ["flush table " + db + ".sbtest1 with read lock",
                       "select sleep(120)",
                       "unlock tables"]
            self.node2.execute_queries(queries)

            # node2 requests the pause, node1 (the writer) receives it.
            fc_sent = self.flow_control_counter(self.node2, 'wsrep_flow_control_sent') - fc_sent_before
            fc_recv = self.flow_control_counter(self.node1, 'wsrep_flow_control_recv') - fc_recv_before
            print("Flow control messages sent by node2: " + str(fc_sent) + ", received by node1: " + str(fc_recv))
            utility_cmd.check_testcase(0 if fc_sent > 0 else 1, "Flow control triggered by locked node2")
            utility_cmd.check_testcase(0 if fc_recv > 0 else 1, "Flow control received by writer node1")

            for node in [self.node1, self.node2]:
                flow_control_status = 'ON'
                count = 1
                while flow_control_status != 'OFF':
                    if count > 30:
                        print("flow control status on node" + str(node.get_node_number()) +
                              " isn't OFF, its = " + flow_control_status)
                        break
                    flow_control_status = node.execute_get_row("show status like 'wsrep_flow_control_status'")[1]
                    time.sleep(1)
                    count = count + 1

            self.node2.execute("set global pxc_strict_mode=ENFORCING")

            # Confirm the flow control test didn't leave the cluster unhealthy.
            for node in self.pxc_nodes:
                utility_cmd.wait_for_wsrep_status(node)

        utility_cmd.check_testcase(0, "Initiating IST test")

        if debug == 'YES':
            print("shutdown node3")
        self.node3.shutdown()
        # Keep node3 down while sysbench keeps writing, so it must rejoin via IST.
        # shutdown() already waits for mysqld to exit; this is not a shutdown wait.
        time.sleep(30)
        utility_cmd.kill_process(sysbench_pid, "sysbench run")
        utility_cmd.restart_cluster_node(self.node3)
        utility_cmd.startup_check(self.node3)
        utility_cmd.wait_for_wsrep_status(self.node3)
        utility_cmd.kill_process(sysbench_pid, "sysbench run", True)
        self.check_ist_used(self.node3)

        utility_cmd.check_testcase(0, "Initiating Node joining test")
        self.sysbench_run('test_one')
        self.sysbench_run('test_two')
        self.sysbench_run('test_three')
        pxc_startup.StartCluster.join_new_node(self.node3, 4, debug=debug, encryption=encryption,
                                               started_nodes=self.pxc_nodes)
        utility_cmd.check_cluster_health(self.pxc_nodes, 4)
        utility_cmd.check_cluster_consistency(self.pxc_nodes, [db, 'test_one', 'test_two', 'test_three'])


cluster_interaction = ClusterInteraction()
utility.test_header('Cluster interaction QA using flow control test')
cluster_interaction.start_pxc()
cluster_interaction.cluster_interaction_qa()
