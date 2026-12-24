"""Run: python3 -m pytest roles/netconf_batch_push/tests"""
import importlib.util
import os

import pytest
from ansible.errors import AnsibleFilterError
from lxml import etree

_spec = importlib.util.spec_from_file_location(
    "netconf_merge", os.path.join(os.path.dirname(__file__), "..", "filter_plugins", "netconf_merge.py")
)
nm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nm)

BASE = "urn:ietf:params:xml:ns:netconf:base:1.0"
NATIVE = "http://cisco.com/ns/yang/Cisco-IOS-XE-native"
SNMP = "http://cisco.com/ns/yang/Cisco-IOS-XE-snmp"
ACL = "http://cisco.com/ns/yang/Cisco-IOS-XE-acl"


def cfg(body):
    return '<config xmlns="%s" xmlns:nc="%s"><native xmlns="%s">%s</native></config>' % (BASE, BASE, NATIVE, body)


LOCATION = cfg('<snmp-server xmlns="%s"><location>lab</location></snmp-server>' % SNMP)
CORE = cfg(
    '<snmp-server xmlns="%s">'
    '<user nc:operation="replace"><username>a</username><v3><auth><sha>secret1</sha></auth>'
    '<priv><aes><bits>128</bits><key>secret2</key></aes></priv></v3></user>'
    '<user nc:operation="replace"><username>b</username></user>'
    "</snmp-server>" % SNMP
)
ACLX = cfg(
    '<ip><access-list><standard xmlns="%s" nc:operation="replace"><name>MGMT</name></standard></access-list></ip>' % ACL
)
SYSLOG = cfg("<logging><trap><severity>informational</severity></trap></logging>")


def q(role, part, xml):
    return {"role": role, "part": part, "xml": xml}


def merged(*payloads):
    return etree.fromstring(nm.netconf_merge(list(payloads))["xml"].encode())


def test_single_native_and_merged_snmp_server():
    root = merged(q("cisco_snmp", "location", LOCATION), q("cisco_snmp", "core", CORE), q("cisco_snmp", "acl", ACLX),
                  q("cisco_syslog", "ios", SYSLOG))
    assert len(root.findall("{%s}native" % NATIVE)) == 1
    native = root[0]
    assert len(native.findall("{%s}snmp-server" % SNMP)) == 1
    assert len(native.find("{%s}snmp-server" % SNMP).findall("{%s}user" % SNMP)) == 2
    assert native.find("{%s}snmp-server/{%s}location" % (SNMP, SNMP)) is not None
    assert native.find("logging") is None and native.find("{%s}logging" % NATIVE) is not None
    assert native.find("{%s}ip" % NATIVE) is not None


def test_namespaces_and_operation_preserved():
    out = nm.netconf_merge([q("a", "x", CORE), q("b", "y", ACLX)])["xml"]
    assert SNMP in out and ACL in out
    root = etree.fromstring(out.encode())
    ops = [e.get("{%s}operation" % BASE) for e in root.iter() if e.get("{%s}operation" % BASE)]
    assert ops.count("replace") == 3


def test_same_leaf_deduplicated_conflict_fails_naming_roles():
    nm.netconf_merge([q("r1", "a", LOCATION), q("r2", "b", LOCATION)])
    other = LOCATION.replace(">lab<", ">other<")
    with pytest.raises(AnsibleFilterError) as exc:
        nm.netconf_merge([q("r1", "a", LOCATION), q("r2", "b", other)])
    assert "r1/a" in str(exc.value) and "r2/b" in str(exc.value) and "location" in str(exc.value)


def test_duplicate_operation_on_same_element_fails():
    with pytest.raises(AnsibleFilterError) as exc:
        nm.netconf_merge([q("r1", "a", ACLX), q("r2", "b", ACLX.replace("<name>MGMT</name>", "<name>MGMT</name><x>1</x>"))])
    assert "r1/a" in str(exc.value)


def test_redact_masks_secrets_only():
    out = nm.netconf_redact(nm.netconf_merge([q("a", "x", CORE)])["xml"])
    assert "secret1" not in out and "secret2" not in out
    assert "<username>a</username>" in out and "<bits>128</bits>" in out


def test_roles_from_error_path():
    paths = nm.netconf_merge([q("cisco_snmp", "location", LOCATION), q("cisco_syslog", "ios", SYSLOG)])["paths"]
    assert nm.netconf_batch_roles(paths, "invalid value for severity") == ["cisco_syslog/ios"]
    assert len(nm.netconf_batch_roles(paths, "unknown")) == 2


def test_roles_from_bad_element_ignores_generic_native():
    paths = nm.netconf_merge([q("cisco_snmp", "location", LOCATION), q("cisco_syslog", "ios", SYSLOG)])["paths"]
    err = ("{'tag': 'unknown-element', 'info': '<error-info><bad-element>snmp-server</bad-element></error-info>', "
           "'path': '/nc:rpc/nc:edit-config/nc:config/ios:native/ios-snmp:snmp-server'}")
    assert nm.netconf_batch_roles(paths, err) == ["cisco_snmp/location"]
