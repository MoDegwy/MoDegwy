"""Jira Cloud REST API v3: إنشاء التذكرة، وإرفاق الصور والفيديوهات، والتعليق.

عند غياب بيانات الاتصال يعمل في وضع «تجريبي»: يسجل التذكرة محليًّا ويعيد مفتاحًا وهميًّا (LOCAL-n)،
حتى يمكن تشغيل البوت واختباره قبل توفر Jira.
"""
from __future__ import annotations

import itertools
import logging
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)

PRIORITY = {"critical": "Highest", "high": "High", "individual": "Medium", None: "Medium"}


def adf(paragraphs: list[str]) -> dict:
    """نص Atlassian Document Format: فقرة لكل سطر."""
    return {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": p}]} if p else {"type": "paragraph", "content": []}
        for p in paragraphs]}


def adf_text(node) -> str:
    """تحويل ADF إلى نص عادي (فقرة لكل سطر)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "hardBreak":
        return "\n"
    inner = "".join(adf_text(c) for c in node.get("content") or [])
    return inner + "\n" if node.get("type") in ("paragraph", "heading", "listItem") else inner


@dataclass
class IssueRequest:
    project: str
    summary: str
    description_lines: list[str]
    issue_type: str = "Task"
    severity: str | None = None
    labels: list[str] = field(default_factory=list)
    component: str | None = None

    def payload(self) -> dict:
        fields = {
            "project": {"key": self.project},
            "summary": self.summary[:250],
            "issuetype": {"name": self.issue_type},
            "description": adf(self.description_lines),
            "labels": [l.replace(" ", "_") for l in self.labels],
            "priority": {"name": PRIORITY.get(self.severity, "Medium")},
        }
        if self.component:
            fields["components"] = [{"name": self.component}]
        return {"fields": fields}


class JiraClient:
    def __init__(self, base_url: str | None, email: str | None, token: str | None, transport=None):
        self.enabled = bool(base_url and email and token)
        self.base_url = (base_url or "").rstrip("/")
        self._local = itertools.count(1)
        self.local_issues: list[dict] = []
        if self.enabled:
            self.http = httpx.Client(base_url=self.base_url, auth=(email, token), timeout=60,
                                     headers={"Accept": "application/json"}, transport=transport)

    def browse_url(self, key: str) -> str | None:
        return f"{self.base_url}/browse/{key}" if self.enabled else None

    def create_issue(self, req: IssueRequest) -> str:
        if not self.enabled:
            key = f"LOCAL-{next(self._local)}"
            self.local_issues.append({"key": key, **req.payload()})
            log.info("Jira غير مُعدّ؛ سُجّلت التذكرة محليًّا %s", key)
            return key
        r = self.http.post("/rest/api/3/issue", json=req.payload())
        if r.status_code == 400 and "priority" in r.text:
            # بعض المشاريع لا تسمح بحقل الأولوية في شاشة الإنشاء
            body = req.payload()
            body["fields"].pop("priority", None)
            r = self.http.post("/rest/api/3/issue", json=body)
        r.raise_for_status()
        return r.json()["key"]

    def attach(self, key: str, filename: str, data: bytes, content_type: str) -> None:
        if not self.enabled:
            return
        r = self.http.post(f"/rest/api/3/issue/{key}/attachments",
                           headers={"X-Atlassian-Token": "no-check"},
                           files={"file": (filename, data, content_type)})
        r.raise_for_status()

    def comment(self, key: str, lines: list[str]) -> None:
        if not self.enabled or not key or key.startswith("LOCAL-"):
            return
        self.http.post(f"/rest/api/3/issue/{key}/comment", json={"body": adf(lines)}).raise_for_status()

    def add_label(self, key: str, label: str) -> None:
        if not self.enabled or not key or key.startswith("LOCAL-"):
            return
        self.http.put(f"/rest/api/3/issue/{key}",
                      json={"update": {"labels": [{"add": label}]}}).raise_for_status()

    def get_issue(self, key: str) -> dict | None:
        """الحالة وفئتها (new|indeterminate|done) والحل والتعليقات كنص."""
        if not self.enabled:
            return None
        r = self.http.get(f"/rest/api/3/issue/{key}", params={"fields": "status,resolution,comment"})
        if r.status_code == 404:
            log.warning("التذكرة %s غير موجودة في Jira", key)
            return None
        r.raise_for_status()
        f = r.json()["fields"]
        comments = (f.get("comment") or {}).get("comments") or []
        return {
            "status": f["status"]["name"],
            "category": f["status"].get("statusCategory", {}).get("key", ""),
            "resolution": (f.get("resolution") or {}).get("name"),
            "comments": [{"id": c["id"], "text": adf_text(c.get("body"))} for c in comments],
        }
