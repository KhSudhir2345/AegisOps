"""
Lightweight log-template mining (Drain-style masking, no external dependency).

Each log line is reduced to a template by masking variable tokens (UUIDs,
numbers, IPs, hex ids, quoted values). Template frequencies are tracked per
service; a template that has never been seen for a service is a strong
anomaly signal (for example the first "downstream_timeout" of a service).
"""

import json
import re
from pathlib import Path

MASKS = [
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I), "<UUID>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<IP>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<HEX>"),
    (re.compile(r"\b[0-9a-f]{12,}\b", re.I), "<HEX>"),
    (re.compile(r"\b\d+(?:\.\d+)?\b"), "<NUM>"),
    (re.compile(r"\"[^\"]*\""), "<STR>"),
]


def mask(text):
    if not text:
        return ""
    for pattern, token in MASKS:
        text = pattern.sub(token, text)
    return text


def template_of(log):
    """Build the template key for one normalized log entry."""
    status = log.get("status_code")
    status_class = f"{int(status) // 100}xx" if isinstance(status, int) else "-"
    url = mask((log.get("url") or "").split("?")[0])
    parts = [
        log.get("level") or "-",
        log.get("event_type") or "-",
        mask(log.get("message") or ""),
        mask(log.get("error_message") or ""),
        log.get("downstream_service") or "-",
        f"{log.get('method') or '-'} {url}" if url else "-",
        status_class,
    ]
    return " | ".join(parts)


class TemplateMiner:

    def __init__(self, state_file=None, warmup_windows=4):
        self.state_file = Path(state_file) if state_file else None
        self.known = {}          # service -> {template: count}
        self.windows_seen = 0
        self.warmup_windows = warmup_windows
        self._load()

    def _load(self):
        if self.state_file and self.state_file.exists():
            try:
                data = json.loads(self.state_file.read_text())
                self.known = data.get("known", {})
                self.windows_seen = data.get("windows_seen", 0)
            except (ValueError, OSError):
                self.known = {}

    def save(self):
        if self.state_file:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps({"known": self.known, "windows_seen": self.windows_seen}))

    def observe_window(self, logs_by_service):
        """
        Update template statistics with one window of logs and return
        {service: {"new_templates": [...], "template_count": n}}.
        """
        result = {}
        learning = self.windows_seen < self.warmup_windows

        for service, logs in logs_by_service.items():
            known = self.known.setdefault(service, {})
            window_templates = {}
            for entry in logs:
                key = template_of(entry)
                window_templates[key] = window_templates.get(key, 0) + 1

            new_templates = [] if learning else [t for t in window_templates if t not in known]

            for key, count in window_templates.items():
                known[key] = known.get(key, 0) + count

            result[service] = {
                "new_templates": new_templates,
                "template_count": len(window_templates),
            }

        self.windows_seen += 1
        return result
