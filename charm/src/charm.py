#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE.md at the repository root for licensing details.

"""Django Charm entrypoint."""

import logging
import typing

import ops
import paas_charm.django

from migration import WordPressMigration

logger = logging.getLogger(__name__)


class SitesCmsCharm(paas_charm.django.Charm):
    """Django Charm service."""

    def __init__(self, *args: typing.Any) -> None:
        """Initialize the instance.

        Args:
            args: passthrough to CharmBase.
        """
        super().__init__(*args)
        self.wordpress_migration = WordPressMigration(self, self._workload_config.container_name)


if __name__ == "__main__":
    ops.main(SitesCmsCharm)
