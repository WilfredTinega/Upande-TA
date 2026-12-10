# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""Someone on an exchange program: employed at their home instance, working
here (or anywhere) for a while. Never an Employee here. See
``upande_ta.upande_ta.exchange``."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate, now_datetime

from upande_ta.upande_ta import exchange


class ExchangeEmployee(Document):
	def onload(self):
		self.set_onload("my_code", exchange.my_code())

	def validate(self):
		self.payroll_number = (self.payroll_number or "").strip()
		self.device_pin = (self.device_pin or "").strip() or None
		if self.flags.from_sync:
			return
		if exchange.is_own(self):
			if not self.source_instance:
				self.source_instance = exchange.my_code() or None
			if not self.origin_id and self.source_instance:
				self.origin_id = f"{self.source_instance}:{self.name}"

		self.home_instance = (self.home_instance or "").strip().upper()
		if exchange.is_own(self) or self.home_instance != exchange.my_code():
			# one received from elsewhere may be on our own payroll
			exchange.get_instance(self.home_instance)
		self.validate_payrolls()
		self.validate_one_per_payroll_number()
		if self.needs_fetch():
			self.fetch_quietly()
		elif self.is_new() and self.link_status == "Linked" and not self.templates:
			# filled in on the form before saving: their home instance's
			# templates come now, so they need no new capture here
			exchange.fetch_home_templates_quietly(self)
		if not self.device_pin and self.payroll_number.isdigit():
			# devices take numeric PINs: an Employee ID (HR-EMP-00003) is no PIN
			self.device_pin = exchange._free_pin(self.payroll_number, self)
		self.validate_device_pin()
		self.validate_program_dates()

	def on_update(self):
		if not self.flags.from_sync:
			exchange.queue_sync(self)

	# ──────────────────────────────────────────────────────────────────

	def validate_payrolls(self):
		"""One row per instance the person is also on the payroll of, other
		than their home; each row shows that instance's company."""
		seen = {self.home_instance}
		companies = {row.instance_code: row.company for row in exchange.instances()}
		for row in self.payrolls:
			row.instance = (row.instance or "").strip().upper()
			row.payroll_number = (row.payroll_number or "").strip()
			if row.instance in seen:
				frappe.throw(
					_("Row #{0}: {1} is already in the Payrolls table or is the Home Instance.").format(
						row.idx, frappe.bold(row.instance)
					)
				)
			seen.add(row.instance)
			if row.instance != exchange.my_code():
				exchange.get_instance(row.instance)
			row.company = companies.get(row.instance) or (
				frappe.defaults.get_global_default("company") if row.instance == exchange.my_code() else None
			)

	def validate_one_per_payroll_number(self):
		"""One record per home and payroll number, whether they are on the
		exchange program or work from HQ."""
		for doctype in exchange.PERSON_DOCTYPES:
			other = frappe.db.get_value(
				doctype,
				{
					"home_instance": self.home_instance,
					"payroll_number": self.payroll_number,
					"name": ["!=", self.name],
				},
			)
			if other:
				frappe.throw(
					_("{0} payroll number {1} is already {2}.").format(
						self.home_instance,
						frappe.bold(self.payroll_number),
						frappe.utils.get_link_to_form(doctype, other),
					)
				)

	def needs_fetch(self) -> bool:
		if self.flags.from_refresh or not (self.home_instance and self.payroll_number):
			return False
		if self.home_instance == exchange.my_code():
			# home is here: nothing to fetch from another instance
			return False
		if self.link_status != "Linked":
			return True
		before = self.get_doc_before_save()
		return bool(
			before
			and (before.home_instance != self.home_instance or before.payroll_number != self.payroll_number)
		)

	def fetch_quietly(self):
		"""Fetch on save without blocking it when home cannot be reached:
		the record is kept, unlinked, and the form says why."""
		try:
			if not exchange.fetch_home_record(self):
				frappe.msgprint(
					exchange.not_found_message(self.home_instance, self.payroll_number),
					indicator="orange",
					title=_("Not Found"),
				)
		except exchange.RemoteError as e:
			self.link_status = "Not Linked"
			frappe.msgprint(
				_("Saved without their details: {0}. Press Fetch from Home once {1} answers.").format(
					e, self.home_instance
				),
				indicator="orange",
				title=_("Home Not Reached"),
			)

	def validate_device_pin(self):
		if not self.device_pin:
			return
		for doctype in exchange.PERSON_DOCTYPES:
			other = frappe.db.get_value(
				doctype, {"device_pin": self.device_pin, "name": ["!=", self.name]}, "name"
			)
			if other:
				frappe.throw(
					_("Device PIN {0} already belongs to {1}. Give {2} another PIN.").format(
						frappe.bold(self.device_pin),
						frappe.utils.get_link_to_form(doctype, other),
						self.full_name or _("this person"),
					)
				)
		employee = frappe.db.get_value("Employee", {"attendance_device_id": self.device_pin}, "name")
		if employee:
			frappe.throw(
				_("Device PIN {0} already belongs to {1} here. Give {2} another PIN.").format(
					frappe.bold(self.device_pin),
					frappe.get_desk_link("Employee", employee),
					self.full_name or _("this person"),
				)
			)

	def validate_program_dates(self):
		if not self.meta.has_field("program_end"):
			return
		if (
			self.program_start
			and self.program_end
			and getdate(self.program_end) < getdate(self.program_start)
		):
			frappe.throw(_("Program End cannot be before Program Start."))

	# ──────────────────────────────────────────────────────────────────
	# Buttons
	# ──────────────────────────────────────────────────────────────────

	@frappe.whitelist()
	def fetch_home_details(self, reset_host: int = 0) -> dict:
		self.check_permission("write")
		try:
			found = exchange.fetch_home_record(self, reset_host=bool(cint(reset_host)))
		except exchange.RemoteError as e:
			exchange._throw_remote(e)
		self.flags.from_refresh = True
		self.save()
		return {
			"found": found,
			"templates": self.flags.templates_fetched or 0,
			"message": None if found else exchange.not_found_message(self.home_instance, self.payroll_number),
		}

	@frappe.whitelist()
	def device_choices(self) -> list:
		on = {d.device_sn: d for d in self.devices}
		return [
			{
				"device_sn": d.device_sn,
				"device_location": d.device_location,
				"online": d.status == "Online",
				"on_device": bool(on.get(d.device_sn) and cint(on[d.device_sn].on_device)),
			}
			for d in exchange.registered_devices()
		]

	@frappe.whitelist()
	def enroll_on_devices(self, devices) -> dict:
		self.check_permission("write")
		exchange._require_device_commands()
		devices = self._devices_arg(devices)
		if not self.device_pin:
			frappe.throw(_("Set a Device PIN first."))
		from_home = self.templates_from_home()
		templates = 0
		for device_sn in devices:
			templates += exchange.push_to_device(self, device_sn)
			self._mark_device(device_sn, _("Enrolled"), on_device=1)
		self.save()
		return {"devices": len(devices), "templates": templates, "from_home": from_home}

	@frappe.whitelist()
	def update_on_devices(self) -> dict:
		self.check_permission("write")
		exchange._require_device_commands()
		devices = [d.device_sn for d in self.devices if cint(d.on_device)]
		if not devices:
			frappe.throw(_("{0} is not on any device yet. Use Enroll on Devices.").format(self.full_name))
		from_home = self.templates_from_home()
		templates = 0
		for device_sn in devices:
			templates += exchange.push_to_device(self, device_sn)
			self._mark_device(device_sn, _("Updated"), on_device=1)
		self.save()
		return {"devices": len(devices), "templates": templates, "from_home": from_home}

	def templates_from_home(self) -> int:
		"""Before putting them on devices here: their templates at home, so
		they are not captured again. Returns how many rows changed. With no
		template at home or here, the devices get the user only."""
		changed = 0
		if self.home_instance and self.link_status == "Linked":
			changed = exchange.fetch_home_templates_quietly(self)
		if not any(r.get(f"{t}_template") for r in self.templates for t in ("fingerprint", "face", "palm")):
			frappe.msgprint(
				_("{0} has no templates at {1} or here: capture them on a device.").format(
					self.full_name or self.name, self.home_instance
				),
				indicator="orange",
				title=_("No Templates"),
			)
		return changed

	@frappe.whitelist()
	def delete_from_devices(self, devices=None) -> dict:
		self.check_permission("write")
		exchange._require_device_commands()
		devices = (
			self._devices_arg(devices)
			if devices
			else [d.device_sn for d in self.devices if cint(d.on_device)]
		)
		for device_sn in devices:
			exchange.delete_from_device(self, device_sn)
			self._mark_device(device_sn, _("Deleted"), on_device=0)
		self.save()
		return {"devices": len(devices)}

	@frappe.whitelist()
	def template_sources(self) -> dict:
		"""Where this person's templates can come from: the devices at their
		home instance holding them, and the devices here."""
		self.check_permission("read")
		out = {"home": [], "home_error": None, "local": self.device_choices()}
		if self.home_instance and self.link_status == "Linked":
			try:
				rows = exchange.home_templates(self)
			except exchange.RemoteError as e:
				out["home_error"] = str(e)
				rows = []
			stored = {r.source_device_sn for r in self.templates}
			out["home"] = [
				{
					"device_sn": r.get("source_device_sn"),
					"device_location": r.get("device_location"),
					"modalities": [
						label
						for prefix, label in (
							("fp", _("Fingerprint")),
							("face", _("Face")),
							("palm", _("Palm")),
						)
						if cint(r.get(f"{prefix}_valid"))
					],
					"stored": r.get("source_device_sn") in stored,
				}
				for r in rows
			]
		return out

	@frappe.whitelist()
	def fetch_templates_from(self, home_devices=None, local_devices=None) -> dict:
		"""Copy the templates of the picked home devices onto this record, and
		ask the picked devices here for theirs (they arrive through
		store_biotemplate)."""
		self.check_permission("write")
		home_devices = frappe.parse_json(home_devices) if isinstance(home_devices, str) else home_devices
		local_devices = self._devices_arg(local_devices) if local_devices else []
		if not home_devices and not local_devices:
			frappe.throw(_("Pick at least one device."))
		copied = 0
		if home_devices:
			try:
				copied = exchange.fetch_home_templates(self, home_devices)
			except exchange.RemoteError as e:
				exchange._throw_remote(e)
		if local_devices:
			exchange._require_device_commands()
			if not self.device_pin:
				frappe.throw(_("Set a Device PIN first."))
			from upande_ta.upande_ta.doctype.biometric_setting.biometric_setting import (
				request_biodata_internal,
			)

			for device_sn in local_devices:
				request_biodata_internal(device_sn, self.device_pin)
				self._mark_device(device_sn, _("Templates requested"))
		self.flags.from_refresh = True
		self.save()
		return {"copied": copied, "requested": len(local_devices)}

	@frappe.whitelist()
	def fetch_templates(self, device_sn: str) -> dict:
		"""Ask a device for this person's templates; they arrive through
		store_biotemplate and are kept in Stored Templates."""
		self.check_permission("write")
		exchange._require_device_commands()
		from upande_ta.upande_ta.doctype.biometric_setting.biometric_setting import request_biodata_internal

		if not self.device_pin:
			frappe.throw(_("Set a Device PIN first."))
		self._devices_arg([device_sn])
		result = request_biodata_internal(device_sn, self.device_pin)
		self._mark_device(device_sn, _("Templates requested"))
		self.save()
		return result

	def _devices_arg(self, devices) -> list:
		devices = frappe.parse_json(devices) if isinstance(devices, str) else (devices or [])
		known = {d.device_sn for d in exchange.registered_devices()}
		unknown = [d for d in devices if d not in known]
		if unknown:
			frappe.throw(_("Not a device in Biometric Setting: {0}").format(", ".join(unknown)))
		if not devices:
			frappe.throw(_("Pick at least one device."))
		return list(dict.fromkeys(devices))

	def _mark_device(self, device_sn, action, on_device=None):
		row = next((d for d in self.devices if d.device_sn == device_sn), None)
		if not row:
			row = self.append("devices", {"device_sn": device_sn})
		row.device_location = exchange.device_location(device_sn)
		row.last_action = action
		row.last_action_on = now_datetime()
		row.result = "Queued"
		if on_device is not None:
			row.on_device = on_device
