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

"""Confirmation for layers whose CRS the Web GIS does not have."""

import html
from typing import Any, Iterable, List, Optional

from qgis.core import (
    QgsApplication,
    QgsLayerTree,
    QgsLayerTreeNode,
    QgsMapLayer,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QMessageBox, QWidget

from nextgis_connect.legacy.ngw.core.ngw_srs import (
    layers_without_srs,
    upload_crs,
)
from nextgis_connect.legacy.settings.ng_connect_settings import (
    NgConnectSettings,
)

CONTEXT = "UploadCrsConfirmation"


def layers_of_nodes(
    nodes: Iterable[QgsLayerTreeNode],
) -> List[Optional[QgsMapLayer]]:
    """Return the layers of layer tree nodes, including those in groups."""
    layers: List[Optional[QgsMapLayer]] = []
    for node in nodes:
        if QgsLayerTree.isLayer(node):
            layers.append(node.layer())
        elif QgsLayerTree.isGroup(node):
            layers.extend(child.layer() for child in node.findLayers())
    return layers


def confirm_upload_crs(
    parent: Optional[QWidget],
    connection: Any,
    layers: Iterable[Optional[QgsMapLayer]],
) -> bool:
    """Ask what to do with layers whose CRS the Web GIS does not have.

    Nothing is asked when layers are uploaded in EPSG:3857 (the default)
    or when the Web GIS has the CRS of every layer. Returns False if the
    user cancels the upload.
    """
    if connection is None or not NgConnectSettings().upload_in_source_crs:
        return True

    missing = layers_without_srs(connection, layers)
    if len(missing) == 0:
        return True

    items = "".join(
        f"<li>{html.escape(layer.name())} ({html.escape(_crs_name(layer))})</li>"
        for layer in missing
    )

    # fmt: off
    message = QgsApplication.translate(
        CONTEXT,
        "The Web GIS does not have the coordinate reference system of these layers:<ul>{}</ul>You can cancel the upload and add the systems to the Web GIS, or upload these layers converted to EPSG:3857."
    )
    # fmt: on

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(
        QgsApplication.translate(
            CONTEXT, "Coordinate reference system not available"
        )
    )
    box.setTextFormat(Qt.TextFormat.RichText)
    box.setText(message.format(items))

    upload_button = box.addButton(
        QgsApplication.translate(CONTEXT, "Upload in EPSG:3857"),
        QMessageBox.ButtonRole.AcceptRole,
    )
    cancel_button = box.addButton(
        QgsApplication.translate(CONTEXT, "Cancel upload"),
        QMessageBox.ButtonRole.RejectRole,
    )
    box.setDefaultButton(cancel_button)
    box.setEscapeButton(cancel_button)

    box.exec()
    return box.clickedButton() == upload_button


def _crs_name(layer: QgsMapLayer) -> str:
    crs = upload_crs(layer)
    if crs is None:
        return ""
    if crs.authid():
        # For example "EPSG:3004 - Monte Mario / Italy zone 2"
        return crs.userFriendlyIdentifier()
    return QgsApplication.translate(CONTEXT, "no EPSG code")
