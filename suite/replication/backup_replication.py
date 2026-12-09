#!/usr/bin/env python3
import os
import sys

cwd = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.normpath(os.path.join(cwd, '../../'))
sys.path.insert(0, parent_dir)
from base_test import *
from config import *
from util import executesql
from util import sysbench_run
from util import utility


class SetupReplication(BaseTest):
    def __init__(self):
        script_dir = os.path.dirname(os.path.realpath(__file__))
        if int(version) < int("080400"):
            my_extra = "--master_info_repository=TABLE --relay_log_info_repository=TABLE"
        else:
            my_extra = None
        super().__init__(extra_config_file=script_dir + '/replication.cnf', my_extra=my_extra)

    def backup_pxc_node(self):
        """ Backup Cluster node using
            Percona XtraBackup tool.
            This method will also do
            sanity check before backup
        """
        pxc_startup.StartCluster.pxb_sanity_check(self.node1, version)
        return pxc_startup.StartCluster.pxb_backup(self.node1, encryption, True, debug)

    def sysbench_run(self, test_db):
        # Sysbench data load
        sysbench = sysbench_run.SysbenchRun(self.node1, debug, workdir)

        sysbench.test_sanity_check(test_db)
        sysbench.test_sysbench_load(test_db, SYSBENCH_TABLE_COUNT, SYSBENCH_THREADS, SYSBENCH_NORMAL_TABLE_SIZE)
        if encryption:
            for i in range(1, int(SYSBENCH_TABLE_COUNT) + 1):
                self.node1.execute('alter table ' + test_db + '.sbtest' + str(i) + " encryption='Y'")

    def data_load(self, test_db):
        queries = ["drop database if exists " + test_db, "create database " + test_db]
        self.node1.execute_queries(queries)
        utility_cmd.check_testcase(0,  "PXC : Replication QA sample DB creation")
        # Random data load
        if os.path.isfile(parent_dir + '/util/executesql.py'):
            execute_sql = executesql.GenerateSQL(self.node1, test_db, 1000)
            execute_sql.create_table()
            utility_cmd.check_testcase(0, "PXC : Replication QA sample data load")

        # Add prepared statement SQLs
        self.node1.execute_queries_from_file(parent_dir + '/util/prepared_statements.sql')
        utility_cmd.check_testcase(0, "PXC : Replication QA prepared statements dataload")

    def check_background_load_running(self, stage: str):
        """ Fail if the background sysbench load on node1 is no longer
            running - the test would then not exercise backup/replication
            under load. Returns the sysbench pid.
        """
        sysbench_pid = utility.sysbench_pid(self.node1)
        if not sysbench_pid:
            print("Background sysbench load on node1 is not running " + stage +
                  "; check " + workdir + "/log/sysbench_read_write_*_node1.log")
        utility_cmd.check_testcase(0 if sysbench_pid else 1, "Background sysbench load running " + stage)
        return sysbench_pid

    @staticmethod
    def check_restored_data(ps_node: DbConnection, test_db):
        """ The PS node is started on the restored backup, so it must
            already hold the sysbench data loaded on the PXC node.
        """
        query = "select count(*) from " + test_db + ".sbtest1"
        try:
            row_count = int(ps_node.execute_get_value(query))
        except QueryExecutionError as query_error:
            print(str(query_error))
            row_count = -1
        # The count can only grow from the prepared table size: with wsrep_auto_increment_control
        # the prepared ids are spread over 1..(table_size * cluster size), so the background load's
        # "DELETE id=X; INSERT id=X" (X <= table_size) often deletes nothing and adds a row.
        expected_min = int(SYSBENCH_NORMAL_TABLE_SIZE)
        if row_count < expected_min:
            print("Expected at least " + str(expected_min) + " rows in " + test_db +
                  ".sbtest1 on restored node, found " + str(row_count))
        utility_cmd.check_testcase(0 if row_count >= expected_min else 1, "PS node holds data restored from backup")


pxc_db = 'pxcdb'
# Upper bound for the background load; it is killed once replication has run against it.
# It must outlast backup + prepare + copy-back + PS startup.
BACKGROUND_LOAD_MAX_TIME = 3600
LOAD_AFTER_REPLICATION_START = 30

utility.test_header("Setup replication using Percona Xtrabackup")

if encryption:
    # TODO: temporarily disabled in encryption mode. Fix the test and enable it.
    print("Skipping backup_replication.py in encryption mode - see TODO in this file")
    exit(SKIP_TEST_EXIT_CODE)

replication_run = SetupReplication()
replication_run.start_pxc()
replication_run.sysbench_run(pxc_db)
replication_run.data_load('pxc_dataload_db')

# Keep a read/write load running on node1 while the backup is taken and restored. Writes
# committed after the backup's binlog position reach the replica only through replication,
# and they update/delete rows that exist only in the backup - so the replica can apply them
# only if it really holds the backed-up data.
sysbench = sysbench_run.SysbenchRun(replication_run.node1, debug, workdir)
sysbench.test_sysbench_oltp_read_write(pxc_db, SYSBENCH_TABLE_COUNT, SYSBENCH_THREADS,
                                       SYSBENCH_NORMAL_TABLE_SIZE, BACKGROUND_LOAD_MAX_TIME, background=True)
time.sleep(10)
replication_run.check_background_load_running("before backup")

backup_dir = replication_run.backup_pxc_node()
replication_run.check_background_load_running("after backup")

replication_run.set_number_of_nodes(1)
# Start PS on the data directory restored from the backup, not a freshly initialized one.
replication_run.start_ps(initialize=False)
ps_node_1 = replication_run.ps_nodes[0]
replication_run.check_restored_data(ps_node_1, pxc_db)
utility_cmd.invoke_replication(replication_run.node1, ps_node_1, utility.RplType.BACKUP_REPLICA,
                               backup_dir=backup_dir, version=version)

# Let the replica apply live changes for a while, then stop the load so it can catch up.
time.sleep(LOAD_AFTER_REPLICATION_START)
sysbench_pid = replication_run.check_background_load_running("after replication start")
utility_cmd.kill_process(sysbench_pid, "sysbench background load")

utility_cmd.wait_for_replica_catchup(replication_run.node1, ps_node_1, version)
utility_cmd.replication_io_status(ps_node_1, version)
utility_cmd.replication_sql_status(ps_node_1, version)
utility_cmd.test_table_count(replication_run.node1, ps_node_1, pxc_db)
utility_cmd.test_table_count(replication_run.node1, ps_node_1, 'pxc_dataload_db')

replication_run.shutdown_nodes()
replication_run.shutdown_nodes(replication_run.ps_nodes)
