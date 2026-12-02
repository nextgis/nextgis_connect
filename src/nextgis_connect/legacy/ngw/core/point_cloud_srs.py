# NextGIS Connect
# Copyright (C) 2026  NextGIS
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, see <https://www.gnu.org/licenses/>.

"""Resolve the registered NGW coordinate system for point-cloud uploads."""

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from osgeo import osr
from qgis.core import QgsCoordinateReferenceSystem, QgsFeedback
from qgis.PyQt.QtCore import QCoreApplication

from nextgis_connect.platform.qgis.errors import DataPreparationError

if TYPE_CHECKING:
    from nextgis_connect.legacy.ngw.qgis.qgis_ngw_connection import (
        QgsNgwConnection,
    )

SRS_COLLECTION_URL = "/api/component/spatial_ref_sys/"


def resolve_upload_srs(
    connection: "QgsNgwConnection",
    upload_id: str,
    layer_crs: QgsCoordinateReferenceSystem,
    layer_name: str,
    feedback: Optional[QgsFeedback],
) -> int:
    """Resolve the destination SRS for an uploaded COPC file.

    :param connection: Connection to the destination NGW server.
    :param upload_id: Identifier of the temporary TUS upload on that server.
    :param layer_crs: CRS assigned to the QGIS layer, used only if the file
        contains no CRS.
    :param layer_name: Display name used in the upload error message.
    :param feedback: Optional feedback for canceling server requests.
    :return: ID of the unique matching SRS in the destination NGW catalog.
    :raises DataPreparationError: If no CRS is available or its catalog match
        is missing or ambiguous.
    """
    inspection = connection.post(
        "/api/component/point_cloud/inspect",
        params={"id": upload_id},
        feedback=feedback,
    )
    file_crs = inspection["crs"]
    # fmt: off
    title = QCoreApplication.translate(
        "PointCloudSrs", 'Cannot upload point-cloud layer "{}".'
    ).format(layer_name)
    # fmt: on

    if file_crs is not None:
        crs_name = file_crs["auth"] or file_crs["display_name"]
        candidates = inspection["srs_candidates"]
    elif layer_crs.isValid():
        crs_name = layer_crs.description() or layer_crs.authid()
        candidates = _find_registered_srs(connection, layer_crs, feedback)
    else:
        # fmt: off
        detail = QCoreApplication.translate(
            "PointCloudSrs",
            "The point-cloud file has no coordinate system. Assign its "
            "coordinate system to the layer in QGIS and try again."
        )
        # fmt: on
        raise DataPreparationError(user_message=title, detail=detail)

    if len(candidates) == 1:
        return candidates[0]["id"]

    # fmt: off
    if not candidates:
        detail = QCoreApplication.translate(
            "PointCloudSrs",
            'The coordinate system "{}" is not registered in Web GIS. '
            'Add it in the "Spatial reference systems" section or ask your '
            "administrator, then try again."
        ).format(crs_name)
    else:
        choices = ", ".join(
            f'{candidate["display_name"]} (#{candidate["id"]})'
            for candidate in candidates
        )
        detail = QCoreApplication.translate(
            "PointCloudSrs",
            'Several registered coordinate systems match "{}": {}. '
            "Upload the file in the Web GIS web interface and select the "
            "coordinate system explicitly."
        ).format(crs_name, choices)
    # fmt: on
    raise DataPreparationError(user_message=title, detail=detail)


def _find_registered_srs(
    connection: "QgsNgwConnection",
    crs: QgsCoordinateReferenceSystem,
    feedback: Optional[QgsFeedback],
) -> List[Dict[str, Any]]:
    """Match the layer CRS against the destination catalog by WKT.

    :param connection: Connection to the destination NGW server.
    :param crs: Valid QGIS layer CRS. Only its horizontal part is compared
        if the CRS is compound.
    :param feedback: Optional feedback for canceling the catalog request.
    :return: All registered SRS records with equivalent definitions.
    """
    source = osr.SpatialReference()
    source.ImportFromWkt(crs.toWkt())
    if source.IsCompound():
        source.StripVertical()
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    matches = []
    for candidate in connection.get(SRS_COLLECTION_URL, feedback=feedback):
        target = osr.SpatialReference()
        target.ImportFromWkt(candidate["wkt"])
        target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        if source.IsSame(target):
            matches.append(candidate)
    return matches
