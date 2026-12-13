"""Free disk space where Guard writes: the git mirrors, the locks and the checkpoints.

The database is often on the same disk. When the disk is full, MariaDB fails too, and nginx cannot
buffer large webhook bodies. On 10 Dec this stopped every pull request event for days.
"""

import shutil
from dataclasses import dataclass
from pathlib import Path

import frappe

from guard import settings

GB = 1024**3


@dataclass
class DiskUsage:
	total: int
	free: int

	@property
	def free_gb(self) -> float:
		return round(self.free / GB, 1)

	@property
	def used_percent(self) -> float:
		return round(100 * (self.total - self.free) / self.total, 1) if self.total else 0.0


class DiskLow(Exception):
	"""Free disk space is below `min_free_disk_gb`. Guard does not start work that writes a lot."""


def root() -> Path:
	"""The folder of Guard's files. It exists before the first mirror does."""
	path = Path(frappe.get_site_path("private", "guard"))
	path.mkdir(parents=True, exist_ok=True)
	return path


def usage() -> DiskUsage:
	total, _used, free = shutil.disk_usage(root())
	return DiskUsage(total=total, free=free)


def low(needed: int = 0) -> bool:
	"""Free space is below the minimum, or below the minimum plus `needed` bytes."""
	minimum = settings.min_free_disk_gb() * GB
	return bool(minimum or needed) and usage().free < minimum + needed


def ensure_space(work: str, needed: int = 0) -> None:
	"""Raise DiskLow before `work` starts when it can fill the disk."""
	if low(needed):
		free = usage().free_gb
		raise DiskLow(
			f"{work} did not start: {free} GB of disk is free, and Guard keeps "
			f"{settings.min_free_disk_gb()} GB free (Guard Settings, Min Free Disk)."
		)
