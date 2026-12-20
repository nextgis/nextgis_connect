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

from pathlib import Path
from types import TracebackType
from typing import Optional, Type, Union

from qgis.core import QgsMapLayer

from nextgis_connect.legacy.detached_editing.utils import (
    DetachedContainerContext,
    container_path,
)
from nextgis_connect.platform.qgis.errors import (
    ContainerError,
    NgConnectExceptionInfoMixin,
)
from nextgis_connect.platform.sqlite import (
    SqliteReadOnlySession,
    SqliteReadWriteSession,
    SqliteSession,
)


class ContainerSessionMixin(SqliteSession):
    """Resolve a detached GeoPackage and report container operation errors."""

    def __init__(
        self, container: Union[QgsMapLayer, Path, DetachedContainerContext]
    ) -> None:
        if isinstance(container, DetachedContainerContext):
            container = container.path
        super().__init__(container_path(container))

    def __exit__(
        self,
        error_type: Optional[Type[BaseException]],
        error: Optional[BaseException],
        error_traceback: Optional[TracebackType],
    ) -> None:
        super().__exit__(error_type, error, error_traceback)
        if isinstance(error, Exception) and not isinstance(
            error, NgConnectExceptionInfoMixin
        ):
            raise ContainerError("Container session error") from error


class ContainerReadOnlySession(ContainerSessionMixin, SqliteReadOnlySession):
    """Read an existing GeoPackage without allowing writes."""


class ContainerReadWriteSession(ContainerSessionMixin, SqliteReadWriteSession):
    """Commit pending changes on successful exit."""
