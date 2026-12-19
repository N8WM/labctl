"""Deployment-independent references to private site data."""
from pathlib import Path

SITE = Path("/etc/labctl")
CONFIG = SITE / "inventory.toml"
MIRROR = SITE / "guests"
