"""Shared entity base / device metadata for FAW-VW entities."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import FawvwCoordinator


def device_info_for(coordinator: FawvwCoordinator) -> dict[str, Any]:
    return {
        "identifiers": {(DOMAIN, coordinator.vin)},
        "name": coordinator.device_name,
        "manufacturer": MANUFACTURER,
        "model": coordinator.model_name or None,
    }


class FawvwEntity(CoordinatorEntity[FawvwCoordinator]):
    """Base entity: every entity belongs to the vehicle device."""

    _attr_has_entity_name = True

    @property
    def device_info(self) -> dict[str, Any]:
        return device_info_for(self.coordinator)
