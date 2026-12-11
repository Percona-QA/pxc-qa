#!/usr/bin/env python3
import os
import re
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
from util import table_checksum


class SSLCheck(BaseTest):
    def __init__(self):
        super().__init__(ssl=True)

    def sysbench_run(self, test_db):
        sysbench = sysbench_run.SysbenchRun(self.node1, debug, workdir)

        sysbench.test_sanity_check(test_db)
        sysbench.test_sysbench_load(test_db, SYSBENCH_TABLE_COUNT, SYSBENCH_THREADS, SYSBENCH_NORMAL_TABLE_SIZE)
        if encryption:
            for i in range(1, int(SYSBENCH_THREADS) + 1):
                self.node1.execute(' alter table ' + test_db + '.sbtest' + str(i) + " encryption='Y'")

    def data_load(self, test_db):
        queries = ['drop database if exists ' + test_db, 'create database ' + test_db]
        self.node1.execute_queries(queries)
        if os.path.isfile(parent_dir + '/util/executesql.py'):
            execute_sql = executesql.GenerateSQL(self.node1, test_db, 1000)
            execute_sql.create_table()
            utility_cmd.check_testcase(0, "SSL QA sample data load")

    def check_ssl_in_use(self):
        """ Fail unless each node serves clients over TLS and Galera
            replication traffic between the nodes is encrypted.
        """
        for node in self.pxc_nodes:
            node_name = "node" + str(node.get_node_number())
            # The test's own connections use the unix socket, which never uses TLS: open a TCP one.
            tcp_node = DbConnection(user=node.get_user(), password='', host='127.0.0.1', port=node.get_port(),
                                    node_num=node.get_node_number(), debug=debug)
            ssl_cipher = tcp_node.execute_get_row("show session status like 'Ssl_cipher'")[1]
            print(node_name + " client connection Ssl_cipher: '" + str(ssl_cipher) + "'")
            utility_cmd.check_testcase(0 if ssl_cipher else 1, "Client connection to " + node_name + " uses SSL")

            provider_options = node.execute_get_value("select @@wsrep_provider_options")
            galera_ssl = re.search(r'socket\.ssl\s*=\s*(\w+)', provider_options)
            galera_ssl = galera_ssl.group(1) if galera_ssl else 'not set'
            print(node_name + " socket.ssl = " + galera_ssl)
            if not node.is_wsrep_cluster():
                print(node_name + " pxc_encrypt_cluster_traffic = " +
                      str(node.execute_get_value("select @@pxc_encrypt_cluster_traffic")))
            utility_cmd.check_testcase(0 if galera_ssl.upper() in ('YES', 'TRUE', 'ON', '1') else 1,
                                       "Galera traffic of " + node_name + " uses SSL (socket.ssl)")


utility.test_header("PXC SSL test")
ssl_run = SSLCheck()
ssl_run.start_pxc()
ssl_run.check_ssl_in_use()
ssl_run.sysbench_run('sbtest')
ssl_run.data_load('pxc_dataload_db')
rqg_dataload = rqg_datagen.RQGDataGen(ssl_run.node1, debug)
rqg_dataload.initiate_rqg('examples', 'test', workdir)
if int(version) < int("080000"):
    checksum = table_checksum.TableChecksum(ssl_run.node1, workdir, pt_basedir, debug)
    checksum.sanity_check(ssl_run.pxc_nodes)
    checksum.data_consistency('test,pxc_dataload_db')
else:
    utility_cmd.check_cluster_consistency(ssl_run.pxc_nodes, ['sbtest', 'pxc_dataload_db', 'test'])