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
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from qgis.core import QgsApplication, QgsSettings
from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtWidgets import QCheckBox

from nextgis_connect.legacy.settings.ng_connect_settings import (
    NgConnectSettings,
)
from nextgis_connect.shared.constants import PLUGIN_SETTINGS_GROUP


def test_settings_page_releases_cache_connections(
    tmp_path: Path, reset_qgis_settings: None
) -> None:
    from nextgis_connect.legacy.settings.ui import (
        ng_connect_settings_page as settings,
    )

    cache = settings.CacheMaintenanceService()
    cache.cache_directory = str(tmp_path)
    connections = []
    open_database = sqlite3.connect

    def track_connection(*args, **kwargs):
        connection = open_database(*args, **kwargs)
        connections.append(connection)
        return connection

    with patch.object(settings.NgConnectInterface, "instance"), patch.object(
        sqlite3, "connect", track_connection
    ):
        page = settings.NgConnectOptionsPageWidget()
        try:
            assert connections
            for connection in connections:
                with pytest.raises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")
        finally:
            page.deleteLater()


def test_update_check_setting_is_saved_only_on_apply(
    reset_qgis_settings,
) -> None:
    from nextgis_connect.legacy.settings.ui import (
        ng_connect_settings_page as settings,
    )

    with patch.object(settings.NgConnectInterface, "instance"):
        page = settings.NgConnectOptionsPageWidget()
        try:
            checkbox = page.findChild(QCheckBox, "checkForUpdatesCheckBox")
            assert checkbox is not None and checkbox.isChecked()
            checkbox.setChecked(False)
            assert NgConnectSettings().check_for_updates
            page.apply()
            assert not NgConnectSettings().check_for_updates
        finally:
            page.deleteLater()


def test_switch_to_nextgis_account_refreshes_tree_once() -> None:
    from nextgis_connect.legacy.settings.ui import (
        ng_connect_settings_page as settings,
    )

    page = MagicMock()
    page._NgConnectOptionsPageWidget__need_reinit = False
    url = "https://example.nextgis.com/"
    page._NgConnectOptionsPageWidget__current_connection = (
        settings.NgwConnection("id", "Example", url, "basic01")
    )
    manager = page._NgConnectOptionsPageWidget__connections_manager
    manager.current_connection = settings.NgwConnection(
        "id", "Example", url, "NextGIS"
    )
    widget = settings.NgConnectOptionsPageWidget
    save = widget._NgConnectOptionsPageWidget__save_current_connection
    with patch.object(settings, "iface") as iface, patch.object(
        QgsApplication, "authManager"
    ) as auth_manager:
        auth_manager.return_value.configAuthMethodKey.return_value = "NextGIS"
        dock = iface.mainWindow.return_value.findChild.return_value
        save(page)
        save(page)
        dock.reinit_tree.assert_called_once_with(force=True)


def test_migration_removes_obsolete_uploading_settings(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings

    _reset_settings_migration()

    qgs_settings = QgsSettings()
    old_settings = QSettings("NextGIS", "NextGIS WEB API")
    old_settings.clear()

    obsolete_qgs_keys = [
        "synchronization/period",
        "uploading/rasterAsCog",
        "uploading/vectorWithVersioning",
        "uploading/renameForbiddenFields",
    ]
    obsolete_old_keys = [
        "upload_cog_rasters",
        "upload_vector_with_versioning",
    ]

    for key in obsolete_qgs_keys:
        qgs_settings.setValue(f"{PLUGIN_SETTINGS_GROUP}/{key}", True)

    for key in obsolete_old_keys:
        old_settings.setValue(key, True)

    try:
        NgConnectSettings()

        for key in obsolete_qgs_keys:
            assert qgs_settings.value(f"{PLUGIN_SETTINGS_GROUP}/{key}") is None

        for key in obsolete_old_keys:
            assert old_settings.value(key) is None
    finally:
        old_settings.clear()
        _reset_settings_migration()


def test_resource_creation_metadata_setting_defaults_to_enabled(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings

    _reset_settings_migration()

    assert NgConnectSettings().add_resource_creation_metadata is True


def test_resource_creation_metadata_setting_can_be_disabled(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings

    _reset_settings_migration()

    settings = NgConnectSettings()
    settings.add_resource_creation_metadata = False

    assert NgConnectSettings().add_resource_creation_metadata is False


def test_svg_embedding_setting_defaults_to_enabled(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings

    _reset_settings_migration()

    assert NgConnectSettings().embed_svg_images_in_qml is True


def test_svg_embedding_setting_can_be_disabled(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings

    _reset_settings_migration()

    settings = NgConnectSettings()
    settings.embed_svg_images_in_qml = False

    assert NgConnectSettings().embed_svg_images_in_qml is False


def test_project_webmap_creation_setting_can_be_disabled(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings

    _reset_settings_migration()

    settings = NgConnectSettings()
    settings.create_webmap_when_uploading_project = False

    assert NgConnectSettings().create_webmap_when_uploading_project is False


def _reset_settings_migration() -> None:
    NgConnectSettings._NgConnectSettings__is_migrated = False
