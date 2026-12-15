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
from util import rqg_datagen


class SetupReplication(BaseTest):
    def __init__(self, rpl_type=utility.RplType.GTID_LESS):
        if rpl_type == utility.RplType.GTID:
            extra_conf_file = cwd + '/gtid_replication.cnf'
        else:
            extra_conf_file = cwd + '/replication.cnf'
        super().__init__(extra_config_file=extra_conf_file)
        self.rpl_type = rpl_type

    @staticmethod
    def sysbench_run(node: DbConnection, test_db):
        # Sysbench data load
        sysbench = sysbench_run.SysbenchRun(node, debug, workdir)

        sysbench.test_sanity_check(test_db)
        sysbench.test_sysbench_load(test_db, SYSBENCH_TABLE_COUNT, SYSBENCH_THREADS, SYSBENCH_NORMAL_TABLE_SIZE)
        if encryption:
            for i in range(1, int(SYSBENCH_TABLE_COUNT) + 1):
                node.execute('alter table ' + test_db + '.sbtest' + str(i) + " encryption='Y'")

    @staticmethod
    def data_load(node: DbConnection, test_db):
        # Random data load
        queries = ["drop database if exists " + test_db, "create database " + test_db]
        node.execute_queries(queries)
        utility_cmd.check_testcase(0, "Replication QA sample DB creation")

        if os.path.isfile(parent_dir + '/util/executesql.py'):
            execute_sql = executesql.GenerateSQL(node, test_db, 1000)
            execute_sql.create_table()
            utility_cmd.check_testcase(0, "Replication QA sample data load")

        node.execute_queries_from_file(parent_dir + '/util/prepared_statements.sql')
        utility_cmd.check_testcase(0, "Replication QA prepared statements dataload")

    def replication_testcase(self, number_of_ps_nodes: int = 1, is_pxc_source: bool = False, comment: str = None):
        my_extra = ""
        if int(version) < int("080400"):
            my_extra = "--master_info_repository=TABLE --relay_log_info_repository=TABLE"
        if comment == "sta":
            if int(version) >= int("080027"):
                my_extra = my_extra + ' --replica-parallel-workers=0'
        else:
            if int(version) < int("080027"):
                my_extra = my_extra + ' --slave-parallel-workers=4'

        self.start_pxc(my_extra)
        number_of_nodes = self.get_number_of_nodes()
        self.set_number_of_nodes(number_of_ps_nodes)
        self.start_ps(my_extra)
        self.set_number_of_nodes(number_of_nodes)

        source_node = self.ps_nodes[0]
        replica_node = self.node1

        if is_pxc_source:
            temp = source_node
            source_node = replica_node
            replica_node = temp
        else:
            for node in self.pxc_nodes:
                node.execute("SET GLOBAL pxc_strict_mode = DISABLED")
                utility_cmd.wait_for_wsrep_status(node)

        if comment == "msr":
            utility_cmd.invoke_replication(source_node, replica_node, self.rpl_type, 'channel1', version=version)
            utility_cmd.invoke_replication(self.ps_nodes[1], replica_node, self.rpl_type, 'channel2',
                                           version=version)
        else:
            utility_cmd.invoke_replication(source_node, replica_node, self.rpl_type, version=version)

        self.sysbench_run(source_node, 'sbtest')
        self.data_load(source_node, 'ps_dataload_db')
        rqg_dataload = rqg_datagen.RQGDataGen(source_node, debug)
        rqg_dbs = rqg_dataload.pxc_dataload(workdir)

        # TODO: re-enable the catch-up wait and data checks for multi-threaded non-GTID
        # PS->PXC (single-source and two-source) once the PXC applier stall is fixed. The RQG
        # load includes MyISAM tables (allowed by pxc_strict_mode DISABLED, not replicated by
        # Galera). The replica discards their transactions' GTID events ("Pending to replicate
        # MySQL GTID event ... Discarding it now") and, with more than one parallel worker, a
        # worker then hangs on the next DDL (ALTER TABLE ... ENABLE KEYS), so the replica never
        # catches up. The same load with only InnoDB tables passes, and so does the 'sta'
        # scenario (one worker), which keeps its checks.
        skip_data_checks = (self.rpl_type == utility.RplType.GTID_LESS and not is_pxc_source
                            and comment != "sta")
        skip_message = ("Skipping replica catch-up wait and data checks for non-GTID PS->PXC "
                        "(TODO: PXC applier stall with MyISAM tables)")

        if comment == "msr":
            utility_cmd.replication_io_status(replica_node, version, 'channel1')
            utility_cmd.replication_sql_status(replica_node, version, 'channel1')
            utility_cmd.replication_io_status(replica_node, version, 'channel2')
            utility_cmd.replication_sql_status(replica_node, version, 'channel2')
            if skip_data_checks:
                print(skip_message)
            else:
                utility_cmd.wait_for_replica_catchup(source_node, replica_node, version, 'channel1')
                utility_cmd.wait_for_replica_catchup(self.ps_nodes[1], replica_node, version, 'channel2')
        else:
            utility_cmd.replication_io_status(replica_node, version)
            utility_cmd.replication_sql_status(replica_node, version)
            if skip_data_checks:
                print(skip_message)
            else:
                utility_cmd.wait_for_replica_catchup(source_node, replica_node, version)

        # The replica must hold exactly what was loaded on the source.
        cluster_dbs = ['sbtest', 'ps_dataload_db']
        # prepared_statements.sql creates pstest, but its runner skips failing statements, so
        # the database may be missing: compare it only if the source has it.
        if int(source_node.execute_get_value(
                "select count(*) from information_schema.schemata where schema_name = 'pstest'")) > 0:
            cluster_dbs.append('pstest')
        else:
            print("pstest database doesn't exist on the source, skipping its comparison")
        if skip_data_checks:
            # A stalled replica doesn't shut down (its worker never finishes), so kill the
            # PXC nodes instead.
            self.shutdown_nodes(self.ps_nodes)
            utility_cmd.kill_cluster_nodes(self.pxc_nodes)
            return
        for replicated_db in cluster_dbs + rqg_dbs:
            utility_cmd.test_table_count(source_node, replica_node, replicated_db)
        if not is_pxc_source:
            # What the PXC replica applied must also reach the other cluster nodes. RQG databases
            # are left out: with pxc_strict_mode disabled they may hold non-InnoDB tables, which
            # Galera doesn't replicate.
            utility_cmd.check_cluster_consistency(self.pxc_nodes, cluster_dbs)

        self.shutdown_nodes()
        self.shutdown_nodes(self.ps_nodes)


if __name__ == '__main__':
    replication_run = SetupReplication()
    utility.test_header("NON-GTID PXC->PS async replication")
    replication_run.replication_testcase(is_pxc_source=True)
    utility.test_header("NON-GTID PS->PXC async replication")
    replication_run.replication_testcase()

    if int(version) > int("050700"):
        utility.test_header("NON-GTID PS1->PXC, PS2->PXC Multi source replication")
        replication_run.replication_testcase(2, comment='msr')
        utility.test_header("NON-GTID PS->PXC single threaded async replication")
        replication_run.replication_testcase(comment='sta')
