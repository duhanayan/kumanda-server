"""Comparing what the fake client answers with what the real client answered (used by the conformance tests).

`differences(expected, actual, rules)` walks both values together. By default everything must be equal. A rule can
relax one place to "same shape" (same keys, same value types, lists with elements of the same shape) or leave it out;
every rule carries its reason, and the test prints the rules it needed, so nothing is tolerated silently.
"""

import re

SHAPE = "shape"    # same type (and for objects the same keys, recursively); the value itself may differ
IGNORE = "ignore"  # not compared at all


class Rule:
    """`template`: regular expression for the endpoint (None: every endpoint). `path`: regular expression for the
    place inside the answer, written like `.gameConfig.customTeam200[].botUuid` (list indexes are left out)."""

    def __init__(self, how, path, reason, template=None):
        self.how, self.reason = how, reason
        self.path = re.compile(path + r"$")
        self.template = re.compile(template) if template else None
        self.used = 0

    def matches(self, template, path):
        return (self.template is None or self.template.search(template)) and self.path.match(path)

    def __repr__(self):
        where = self.template.pattern if self.template else "*"
        return f"{self.how:6} {where} {self.path.pattern[:-1]}: {self.reason}"


def kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "float" if isinstance(value, float) else "int"
    return {str: "string", list: "list", dict: "object"}[type(value)]


def _short(value):
    text = repr(value)
    return text if len(text) <= 90 else text[:87] + "..."


def differences(expected, actual, rules=(), template="", path="", shape_only=False):
    """List of texts, one per place where `actual` is not what `expected` asks for."""
    for rule in rules:
        if rule.matches(template, path):
            rule.used += 1
            if rule.how == IGNORE:
                return []
            shape_only = True
            break
    ke, ka = kind(expected), kind(actual)
    if ke != ka:
        return [f"{path or '.'}: {ke} {_short(expected)} != {ka} {_short(actual)}"]
    out = []
    if ke == "object":
        for key in sorted(set(expected) | set(actual)):
            sub = f"{path}.{key}"
            if key not in actual or key not in expected:
                rule = next((r for r in rules if r.matches(template, sub)), None)
                if rule is not None and rule.how == IGNORE:
                    rule.used += 1
                    continue
                out.append(f"{sub}: {'missing' if key not in actual else 'not in the real answer'}")
                continue
            out += differences(expected[key], actual[key], rules, template, sub, shape_only)
    elif ke == "list":
        sub = f"{path}[]"
        if shape_only:
            # Every element must look like one of the real elements.
            for item in actual if expected else []:
                best = min((differences(e, item, rules, template, sub, True) for e in expected[:8]), key=len)
                out += best
        elif len(expected) != len(actual):
            out.append(f"{path or '.'}: {len(expected)} elements != {len(actual)}")
        else:
            for e, a in zip(expected, actual):
                out += differences(e, a, rules, template, sub, False)
    elif not shape_only and expected != actual:
        out.append(f"{path or '.'}: {_short(expected)} != {_short(actual)}")
    return out


def unused(rules):
    return [r for r in rules if not r.used]
