#!/usr/bin/env python3
import os
import sys

cwd = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.normpath(os.path.join(cwd, '../../'))
sys.path.insert(0, parent_dir)
from base_test import *
from util import utility
from util import rqg_datagen


class PXCUpgrade(BaseTest):
    def __init__(self):
        super().__init__(vers=Version.LOWER)

    def rolling_replacement(self, check_dbs: list[str]):
        """ Join three upgraded nodes, then remove the three old ones, leaving
            a cluster of upgraded nodes only that must hold the same data.
        """
        old_nodes = list(self.pxc_nodes)
        node = self.node3
        for i in [4, 5, 6]:
            node = pxc_startup.StartCluster.join_new_upgraded_node(node, i, debug, encryption,
                                                                   started_nodes=self.pxc_nodes)
        utility_cmd.check_cluster_health(self.pxc_nodes)
        # Upgraded nodes against the old node1, the source of the data.
        utility_cmd.check_cluster_consistency(self.pxc_nodes, check_dbs)

        for old_node in old_nodes:
            old_node.shutdown()
            self.pxc_nodes.remove(old_node)
            utility_cmd.wait_for_cluster_size(self.pxc_nodes[0], len(self.pxc_nodes))
        utility_cmd.check_cluster_health(self.pxc_nodes)

        # The upgraded cluster must still accept writes on every node.
        self.pxc_nodes[0].execute("create database if not exists " + db)
        for new_node in self.pxc_nodes:
            new_node.execute("create table if not exists " + db + ".replacement_check "
                             "(id int primary key auto_increment, node int)")
            new_node.execute("insert into " + db + ".replacement_check (node) values (" +
                             str(new_node.get_node_number()) + ")")
        utility_cmd.check_cluster_consistency(self.pxc_nodes, check_dbs + [db])


utility.test_header("PXC Upgrade test : Upgrading from PXC-" + lower_version + " to PXC-" + upper_version)
utility.test_scenario_header("Rolling replacement upgrade without active workload")
upgrade_qa = PXCUpgrade()
upgrade_qa.start_pxc()
rqg_dataload = rqg_datagen.RQGDataGen(upgrade_qa.node1, debug)
rqg_dbs = rqg_dataload.pxc_dataload(workdir)
upgrade_qa.rolling_replacement(rqg_dbs)
upgrade_qa.shutdown_nodes()
