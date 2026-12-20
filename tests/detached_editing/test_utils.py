# NextGIS Connect
# Copyright (C) 2026  NextGIS
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or any
# later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, see <https://www.gnu.org/licenses/>.

import sqlite3
import unittest
from pathlib import Path

import pytest

from nextgis_connect.legacy.detached_editing import utils
from nextgis_connect.legacy.detached_editing.container.editing import (
    ContainerReadOnlySession,
    ContainerReadWriteSession,
)
from tests.detached_editing.utils import mock_container
from tests.ng_connect_testcase import NgConnectTestCase, TestData


def test_container_read_only_session_rejects_writes(tmp_path: Path) -> None:
    path = tmp_path / "container.gpkg"
    with ContainerReadWriteSession(path) as cursor:
        cursor.execute("CREATE TABLE items (id INTEGER)")
        cursor.execute("INSERT INTO items VALUES (1)")

    with pytest.raises(utils.ContainerError) as failure:
        with ContainerReadOnlySession(path) as cursor:
            cursor.execute("DELETE FROM items")
    assert isinstance(failure.value.__cause__, sqlite3.OperationalError)
    with ContainerReadOnlySession(path) as cursor:
        cursor.execute("SELECT id FROM items")
        assert cursor.fetchall() == [(1,)]


class TestDetachedLayerEditingUtils(NgConnectTestCase):
    def test_container_path(self) -> None:
        layer_path = self.data_path(TestData.Points)
        self.assertEqual(utils.container_path(layer_path), layer_path)
        self.assertEqual(
            utils.container_path(self.layer(TestData.Points)), layer_path
        )
        self.assertEqual(
            utils.container_path(f"{layer_path}|layername=points_layer"),
            layer_path,
        )

    def test_detached_layer_uri(self) -> None:
        layer_path = self.data_path(TestData.Points)
        layer_uri = self.layer_uri(TestData.Points)
        self.assertEqual(utils.detached_layer_uri(layer_path), layer_uri)

    @mock_container(TestData.Points)
    def test_detached_layer_uri_uses_context_metadata(
        self, container_mock, _qgs_layer
    ) -> None:
        self.assertEqual(
            utils.detached_layer_uri(container_mock.context),
            f"{container_mock.path}|layername="
            f"{container_mock.metadata.table_name}",
        )

    def test_is_ngw_container(self) -> None:
        with self.subTest("With path"):
            layer_path = self.data_path(TestData.Points)
            self.assertFalse(utils.is_ngw_container(layer_path))
            # TODO true

        with self.subTest("With layer"):
            layer = self.layer(TestData.Points)

            layer.setCustomProperty("ngw_is_detached_layer", True)
            self.assertTrue(utils.is_ngw_container(layer))
            layer.setCustomProperty("ngw_is_detached_layer", False)
            self.assertFalse(utils.is_ngw_container(layer))

    @mock_container(TestData.Points)
    def test_is_ngw_container_with_detached_container_path(
        self, container_mock, _qgs_layer
    ) -> None:
        self.assertTrue(utils.is_ngw_container(container_mock.path))

    def test_reset_container_properties(self) -> None:
        layer = self.layer(TestData.Points)

        layer.setCustomProperty("ngw_is_detached_layer", True)
        layer.setCustomProperty("ngw_connection_id", "connection")
        layer.setCustomProperty("ngw_instance_id", "instance")
        layer.setCustomProperty("ngw_resource_id", 1)

        utils.reset_container_properties(layer)

        self.assertIsNone(layer.customProperty("ngw_is_detached_layer"))
        self.assertIsNone(layer.customProperty("ngw_connection_id"))
        self.assertIsNone(layer.customProperty("ngw_instance_id"))
        self.assertIsNone(layer.customProperty("ngw_resource_id"))


if __name__ == "__main__":
    unittest.main()
