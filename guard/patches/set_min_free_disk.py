"""Store the default of Min Free Disk on sites that had Guard Settings before the field.

Guard reads a missing value as 10 GB. But the form and the API show it as 0, and the next save of
Guard Settings stores that 0, which turns the disk check off.
"""

import frappe

from guard.settings import DEFAULT_MIN_FREE_DISK_GB
from guard.utils import db


def execute():
	stored = db.scalar(
		"SELECT 1 FROM `tabSingles` WHERE doctype = 'Guard Settings' AND field = 'min_free_disk_gb'"
	)
	if not stored:
		frappe.db.set_single_value("Guard Settings", "min_free_disk_gb", DEFAULT_MIN_FREE_DISK_GB)
