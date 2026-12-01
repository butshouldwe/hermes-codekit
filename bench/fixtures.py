"""Deterministic synthetic inputs. No real repository or session content."""

from __future__ import annotations


def skill_doc(sections: int = 12) -> str:
    """A SKILL.md-shaped document: frontmatter, then a markdown body."""
    front = [
        "---",
        "name: example-skill",
        'description: "Use when testing the parser. Keeps a quoted: colon."',
        "version: 1.4.2",
        "author: codekit bench",
        "license: MIT",
        "metadata:",
        "  hermes:",
        "    tags: [bench, parser, frontmatter, yaml]",
        "    related_skills:",
        "      - one-skill",
        "      - another-skill",
        "    requires: |",
        "      python >= 3.11",
        "      no third-party packages",
        "---",
    ]
    body = []
    for i in range(sections):
        body.append(f"## Section {i}\n")
        body.extend(f"- step {i}.{j}: do the thing with `code` and a [link](#x)" for j in range(8))
        body.append("")
    return "\n".join(front + body) + "\n"


def config_doc(services: int = 40) -> str:
    """A config.yaml-shaped document with nested mappings, lists and block scalars."""
    lines = ["model:", "  default: example/model-1", "  timeout: 300", "toolsets:"]
    lines += [f"  - toolset-{i}" for i in range(20)]
    lines.append("services:")
    for i in range(services):
        lines += [
            f"  svc_{i}:",
            f"    enabled: {'true' if i % 2 else 'false'}",
            f"    port: {8000 + i}",
            f"    ratio: {i}.5",
            f"    owner: 'team {i % 7}'",
            "    tags: [a, b, c]",
            "    env:",
            f"      - name: VAR_{i}",
            "        value: x",
            "    note: >",
            "      folded text that",
            "      spans two lines",
        ]
    return "\n".join(lines) + "\n"


def source_file(lines: int = 5000) -> str:
    """A Python-shaped file with unique anchors every 250 lines."""
    out = []
    for i in range(lines):
        if i % 250 == 0:
            out.append(f"ANCHOR_{i // 250} = {i}  # unique")
        else:
            out.append(f"    value_{i} = compute(value_{i - 1}, {i % 17})")
    return "\n".join(out) + "\n"


def edit_pairs(count: int = 20) -> list[tuple[str, str]]:
    return [(f"ANCHOR_{i} = {i * 250}", f"ANCHOR_{i} = {i * 250 + 1}") for i in range(count)]
