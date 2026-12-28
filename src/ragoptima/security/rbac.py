"""Route -> permission policy (single table, default-deny for unknown mutations).

Kept central on purpose: routes added by other modules (datasets, connectors, analytics...) are
protected automatically - reads need ``read``, any other method needs at least ``run`` - and
sensitive areas are listed explicitly below. Adding an explicit rule is the way to tighten.
"""

from __future__ import annotations

import re

from ragoptima.security.auth import Permission

PUBLIC_PATTERNS = [
    re.compile(r"^/health(/.*)?$"),
    re.compile(r"^/docs(/.*)?$"),
    re.compile(r"^/redoc$"),
    re.compile(r"^/openapi\.json$"),
]

# (method or "*", path regex, permission) - first match wins
RULES: list[tuple[str, re.Pattern[str], Permission]] = [
    ("*", re.compile(r"^/api/(admin|audit|connection-settings)(/.*)?$"), Permission.MANAGE),
    ("POST", re.compile(r"^/api/optimization/[^/]+/export$"), Permission.APPROVE),
    ("POST", re.compile(r"^/api/jobs(/.*)?$"), Permission.RUN),
    ("POST", re.compile(r"^/api/optimization/start$"), Permission.RUN),
    ("POST", re.compile(r"^/api/evaluations/baseline$"), Permission.RUN),
]


def is_public(path: str) -> bool:
    return any(p.match(path) for p in PUBLIC_PATTERNS)


def required_permission(method: str, path: str) -> Permission:
    m = method.upper()
    for rule_method, pattern, perm in RULES:
        if (rule_method == "*" or rule_method == m) and pattern.match(path):
            return perm
    return Permission.READ if m in {"GET", "HEAD", "OPTIONS"} else Permission.RUN
