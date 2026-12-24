"""Merge queued NETCONF <config> fragments into one <config> document.

netconf_merge(payloads) -> {'xml': str, 'parts': [str], 'paths': {path: [role/part, ...]}}
netconf_redact(xml)     -> xml with SNMP secrets masked (for printing / dry-run files)
netconf_batch_roles(paths, error_text) -> roles that contributed to the path named in a device error
"""
from __future__ import absolute_import, division, print_function

__metaclass__ = type

import re

from ansible.errors import AnsibleFilterError
from lxml import etree

NC_BASE = "urn:ietf:params:xml:ns:netconf:base:1.0"
OP_ATTR = "{%s}operation" % NC_BASE
SECRET_PARENTS = {"auth", "priv"}
SECRET_LEAVES = {"key", "password", "secret"}
KEEP_LEAVES = {"bits"}
# Leading leaves with these names identify a list entry (YANG key). Any other element is a container
# and is merged with its same-named sibling. Add names here when a new role queues a keyed list.
KEY_NAMES = {
    "name", "id", "username", "ip-address", "ipv4-host", "ipv6-host", "sequence", "seqNum",
    "interface-name", "vrf", "number", "index", "grpname", "context-name", "type",
}


def _local(tag):
    return etree.QName(tag).localname


def _is_leaf(el):
    return len(el) == 0


def _key_sig(el):
    """Texts of the leading key-named leaf children (YANG list keys come first in edit-config)."""
    sig = []
    for child in el:
        if not _is_leaf(child) or _local(child.tag) not in KEY_NAMES:
            break
        sig.append((child.tag, (child.text or "").strip()))
    return tuple(sig)


def _find_match(dst, src):
    sig = _key_sig(src)
    for cand in dst:
        if cand.tag != src.tag:
            continue
        if _key_sig(cand) == sig:
            return cand
    return None


def _merge(dst, src, path, who, prov, owners):
    """Merge element src into container dst. owners maps path -> set of fragment ids that wrote it."""
    here = "%s/%s" % (path, _local(src.tag))
    match = _find_match(dst, src)
    if match is None:
        new = etree.fromstring(etree.tostring(src))
        dst.append(new)
        _record(new, here, who, prov, owners)
        return
    prior = owners.get(here, set())
    if _is_leaf(src) and _is_leaf(match):
        if (src.text or "").strip() == (match.text or "").strip():
            prov.setdefault(here, []).append(who)
            return
        raise AnsibleFilterError(
            "NETCONF batch conflict at %s: %s sets %r but %s already set %r"
            % (here, who, (src.text or "").strip(), ", ".join(sorted(prior)) or "?", (match.text or "").strip())
        )
    if prior and who not in prior and (src.get(OP_ATTR) or match.get(OP_ATTR)):
        raise AnsibleFilterError(
            "NETCONF batch conflict at %s: %s and %s both touch an element carrying nc:operation"
            % (here, who, ", ".join(sorted(prior)))
        )
    owners.setdefault(here, set()).add(who)
    prov.setdefault(here, []).append(who)
    for child in src:
        _merge(match, child, here, who, prov, owners)


def _record(el, path, who, prov, owners):
    owners.setdefault(path, set()).add(who)
    prov.setdefault(path, []).append(who)
    for child in el:
        _record(child, "%s/%s" % (path, _local(child.tag)), who, prov, owners)


def netconf_merge(payloads):
    if not payloads:
        raise AnsibleFilterError("netconf_merge: no payloads queued")
    root = etree.Element("{%s}config" % NC_BASE, nsmap={None: NC_BASE, "nc": NC_BASE})
    prov, owners, parts = {}, {}, []
    for p in payloads:
        who = "%s/%s" % (p.get("role", "?"), p.get("part", "?"))
        parts.append(who)
        try:
            frag = etree.fromstring(str(p["xml"]).strip().encode("utf-8"))
        except etree.XMLSyntaxError as exc:
            raise AnsibleFilterError("netconf_merge: %s queued invalid XML: %s" % (who, exc))
        if frag.tag != "{%s}config" % NC_BASE:
            raise AnsibleFilterError("netconf_merge: %s payload root must be <config> (got %s)" % (who, frag.tag))
        for child in frag:
            _merge(root, child, "", who, prov, owners)
    xml = etree.tostring(root, pretty_print=True).decode("utf-8")
    return {"xml": xml, "parts": parts, "paths": {k: sorted(set(v)) for k, v in prov.items()}}


def netconf_redact(xml):
    root = etree.fromstring(xml.strip().encode("utf-8"))
    for el in root.iter():
        if not isinstance(el.tag, str) or not _is_leaf(el) or not (el.text or "").strip():
            continue
        name = _local(el.tag)
        if name in KEEP_LEAVES:
            continue
        in_secret = any(_local(a.tag) in SECRET_PARENTS for a in el.iterancestors() if isinstance(a.tag, str))
        if name in SECRET_LEAVES or in_secret:
            el.text = "********"
    return etree.tostring(root, pretty_print=True).decode("utf-8")


def netconf_batch_roles(paths, error_text):
    """Roles whose queued parts match the element named in a device error; all roles when nothing matches.

    Prefers <bad-element>; otherwise the deepest queued element whose name appears in the error text. The
    error path always names the top-level container (e.g. native), so shallow matches are ignored.
    """
    error_text = str(error_text)
    paths = paths or {}
    everyone = sorted(set(w for whos in paths.values() for w in whos))
    bad = re.search(r"bad-element>\s*([\w:.-]+)", error_text)
    wanted = bad.group(1).split(":")[-1] if bad else None

    def named(leaf):
        return bool(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(leaf), error_text))

    cands = []
    for path, whos in paths.items():
        parts = [x for x in path.split("/") if x]
        if not parts:
            continue
        leaf = parts[-1]
        if (wanted and leaf == wanted) or (not wanted and len(parts) > 1 and named(leaf)):
            cands.append((len(parts), path, whos))
    if not cands:
        return everyone
    deepest = max(d for d, _, _ in cands)
    hit = set()
    for d, _, whos in cands:
        if d == deepest:
            hit.update(whos)
    return sorted(hit)


class FilterModule(object):
    def filters(self):
        return {
            "netconf_merge": netconf_merge,
            "netconf_redact": netconf_redact,
            "netconf_batch_roles": netconf_batch_roles,
        }
