"""Add website and Settings."""

from __future__ import annotations

import json
import re

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)  # fmt: skip

from .sites import Site, SiteError, home, site_names
from .theme import code_font, label

MCP_EXAMPLE = """{
  "mcpServers": {
  }
}
"""


def _wrapped(text: str):
    out = label(text, dim=True)
    out.setWordWrap(True)
    return out


class _Dialog(QDialog):
    def __init__(self, parent, title: str, width: int) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.problem = label()
        self.problem.setWordWrap(True)
        self.problem.setStyleSheet("color: #e07a7a")
        self.problem.hide()
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 16, 18, 16)
        self.body.setSpacing(12)

    def finish(self, accept: str) -> None:
        kinds = QDialogButtonBox.StandardButton
        buttons = QDialogButtonBox(kinds.Ok | kinds.Cancel)
        buttons.button(kinds.Ok).setText(accept)
        buttons.accepted.connect(self._try)
        buttons.rejected.connect(self.reject)
        self.body.addWidget(self.problem)
        self.body.addWidget(buttons)

    def _try(self) -> None:
        try:
            self.apply()
        except (SiteError, ValueError, OSError) as e:
            self.problem.setText(str(e))
            self.problem.show()
        else:
            self.accept()

    def apply(self) -> None:
        raise NotImplementedError


class AddSite(_Dialog):
    def __init__(self, parent) -> None:
        super().__init__(parent, "Add website", 460)
        self.site: Site | None = None
        self.name = QLineEdit()
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://")
        form = QFormLayout()
        form.addRow("Name", self.name)
        form.addRow("Address", self.url)
        self.work = QCheckBox("I sign in with a smart card or my Windows work account")
        self.work.setToolTip("The website then opens in its own Edge window")
        form.addRow("", self.work)
        self.body.addLayout(form)
        self.body.addWidget(
            _wrapped(
                "Check that the website's terms, or your employer's policy, allow tools like this. "
                "Project files the AI reads are sent to the website."
            )
        )
        self.finish("Add")

    def apply(self) -> None:
        name = re.sub(r"[^a-z0-9_-]+", "-", self.name.text().strip().lower()).strip("-")
        if not name:
            raise ValueError("Enter a name.")
        if name in site_names():
            raise ValueError(f"There is already a website named {name}.")
        url = self.url.text().strip()
        self.site = Site(
            name=name,
            url=url if "://" in url else f"https://{url}",
            open_in="edge" if self.work.isChecked() else "app",
        )
        self.site.save()


class Settings(_Dialog):
    def __init__(self, parent, site: Site) -> None:
        super().__init__(parent, "Settings", 620)
        self.site = site
        self.mcp_changed = False

        form = QFormLayout()
        self.auto = QCheckBox("Press send for me")
        self.auto.setChecked(site.submit == "auto")
        form.addRow("Sending", self.auto)
        note = "Only turn this on if the website's terms allow automated use."
        if site.name == "duck":
            note += ' Duck.ai\'s terms (25 December 2026) prohibit "automated querying".'
        form.addRow("", _wrapped(note))
        self.fields: dict[str, QLineEdit] = {}
        for key, title in (
            ("url", "Address"),
            ("input", "Message box selector"),
            ("send", "Send button selector"),
            ("reply", "Reply text selector"),
            ("busy", "Still-writing selector"),
            ("auth_servers", "Windows sign-in hosts"),
        ):
            self.fields[key] = QLineEdit(str(getattr(site, key)))
            form.addRow(title, self.fields[key])
        self.fields["busy"].setPlaceholderText("something shown only while the AI writes")
        self.fields["auth_servers"].setPlaceholderText("*.corp.example (takes effect on restart)")
        self.max_chars = QSpinBox(minimum=6000, maximum=1_000_000, singleStep=1000)
        self.max_chars.setValue(site.max_chars)
        form.addRow("Longest message", self.max_chars)
        self.stable = QDoubleSpinBox(minimum=0.5, maximum=60, singleStep=0.5, suffix=" s")
        self.stable.setValue(site.stable_seconds)
        form.addRow("Reply is done after", self.stable)
        page = QWidget()
        page.setLayout(form)

        self.mcp_file = home() / "mcp.json"
        self.mcp_before = (
            self.mcp_file.read_text(encoding="utf-8") if self.mcp_file.exists() else MCP_EXAMPLE
        )
        self.mcp = QPlainTextEdit(self.mcp_before)
        self.mcp.setFont(code_font())
        servers = QWidget()
        layout = QVBoxLayout(servers)
        layout.addWidget(
            _wrapped(
                "The same format other MCP clients use. ${NAME} is replaced by an environment "
                "variable, so tokens need not be stored here."
            )
        )
        layout.addWidget(self.mcp)

        tabs = QTabWidget()
        tabs.addTab(page, f"Website: {site.name}")
        tabs.addTab(servers, "MCP servers")
        self.body.addWidget(tabs)
        self.finish("Save")

    def apply(self) -> None:
        text = self.mcp.toPlainText()
        if text != self.mcp_before:
            try:
                data = json.loads(text)
            except json.JSONDecodeError as e:
                raise ValueError(f"MCP servers: line {e.lineno}: {e.msg}") from e
            if not isinstance(data, dict) or not isinstance(data.get("mcpServers"), dict):
                raise ValueError('MCP servers: "mcpServers" must be an object.')
        values = {k: f.text().strip() for k, f in self.fields.items()}
        values |= {
            "submit": "auto" if self.auto.isChecked() else "manual",
            "max_chars": self.max_chars.value(),
            "stable_seconds": self.stable.value(),
        }
        old = vars(self.site)
        hosts = old["hosts"] if values["url"] == old["url"] else []
        self.site = Site(**(old | values | {"hosts": hosts}))
        self.site.save()
        if text != self.mcp_before:
            self.mcp_file.parent.mkdir(parents=True, exist_ok=True)
            self.mcp_file.write_text(text, encoding="utf-8")
            self.mcp_changed = True
