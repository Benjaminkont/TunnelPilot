"""Pure M1 routing decisions for connections already in scope."""
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal

Pool = Literal["ai", "general"]
Kind = Literal["domain", "suffix", "keyword", "process"]


@dataclass(frozen=True)
class Rule:
    kind: Kind
    value: str
    pool: Pool
    override: bool = False

    def __post_init__(self):
        if self.kind not in ("domain", "suffix", "keyword", "process"):
            raise ValueError("invalid matcher")
        if self.pool not in ("ai", "general") or not self.value.strip("*. "):
            raise ValueError("invalid pool or empty matcher")
        if type(self.override) is not bool:
            raise ValueError("invalid override")

    def matches(self, host, process):
        value = self.value.lower()
        if self.kind == "process":
            return bool(process) and process.lower() == value
        if not host:
            return False
        if self.kind == "keyword":
            return value in host
        value = value.rstrip(".")
        if self.kind == "domain":
            return host == value
        value = value.removeprefix("*.")
        return host == value or host.endswith("." + value)


@dataclass(frozen=True)
class Evidence:
    key: str
    process: str
    observed: float


def identify(key, rows, now, max_age):
    """key must come from trusted flow correlation, never a hostname alone."""
    if not key:
        return None
    matches = [r for r in rows if r.key == key]
    if len(matches) != 1 or not 0 <= now - matches[0].observed <= max_age:
        return None
    return matches[0].process or None


BUILTINS = (Rule("suffix", "chatgpt.com", "ai"),
            Rule("suffix", "openai.com", "ai"),
            Rule("process", "Codex", "ai"))


def decide(host, process=None, rules=()):
    host = host.lower().rstrip(".")
    try:
        ip_address(host)
    except ValueError:
        pass
    else:
        host = ""
    protected = any(r.matches(host, process) for r in BUILTINS)
    for index, rule in enumerate(rules):
        if (not protected or rule.override) and rule.matches(host, process):
            return rule.pool, f"custom:{index}"
    return ("ai", "builtin") if protected else ("general", "fallback")
