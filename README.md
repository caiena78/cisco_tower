# Cisco management baseline (Ansible / Tower)

Ansible roles and playbooks that configure the management plane of Cisco devices from the NetBox
inventory: **SNMPv3**, **TACACS+ AAA** (plus the matching Cisco ISE device entry) and **remote syslog**.
They consolidate nine single-purpose repos into three roles and two helpers.

Platforms: Cisco IOS / IOS-XE, NX-OS, and (AAA only) AireOS WLC; IOS over telnet for old images.

> **Status:** the roles were checked with `ansible-playbook --syntax-check`, `ansible-lint --profile min`
> and rendering the generated commands/XML against sample data. They have **not** yet been run against real
> devices, NetBox or ISE. Run `--check --diff` on one lab device per platform first (see [Validation](#validation)).

## Layout

```
site_baseline.yml          # everything: platform + facts, then snmp, aaa, syslog (tagged)
snmp_acl_update.yml        # only the SNMP management ACL, refreshed from NetBox
collections/requirements.yml
.env                       # Vault location and field names only - no secrets
roles/
  netbox_network_os/       # sets ansible_network_os from the NetBox platform
  network_facts/           # platform, NETCONF/CLI transport, NetBox site, management interface/VRF
  cisco_snmp/              # SNMPv3, management ACL, communities, ISE sync
  cisco_aaa/               # TACACS+ AAA on IOS/IOS-XE (ssh/telnet), NX-OS, AireOS + ISE sync
  cisco_syslog/            # remote syslog on IOS/IOS-XE and NX-OS
```

Each role has its own `README.md` with variables, behavior and an old-to-new variable migration table.

## Requirements

* **Collections:** `ansible-galaxy collection install -r collections/requirements.yml`
  (`cisco.ios`, `cisco.nxos`, `ansible.netcommon`, `ansible.utils`, `community.network`, `netbox.netbox`)
* **Execution environment (Tower):** Python `ncclient` and `xmltodict` (NETCONF)
* **NetBox:** devices with a **platform** set (see [NetBox data](#netbox-data))
* **Devices:** SSH reachable. NETCONF is optional: `netconf-yang` (IOS-XE) / `feature netconf` (NX-OS).
  The roles never enable NETCONF on a device.

## Credentials

Nothing secret is stored in this repo. NetBox values are fetched from Vault (see `.env` for the Vault
address, mount, path and field names):

```bash
vault login                      # or export VAULT_TOKEN
set -a; source .env; set +a      # exports NETBOX_API (URL) / NETBOX_TOKEN for the run
```

In Tower, supply them through a credential or the job template environment. The roles read
`NETBOX_API` (URL) and `NETBOX_TOKEN` from the environment and stop with a clear message if they are empty.

Also keep these in Vault / Tower credentials (never in `group_vars`):

| Needed by | Variables |
|---|---|
| `cisco_snmp` | SNMPv3 user passwords (`cisco_snmp.users[*].auth_pass`, `priv_pass`) |
| `cisco_aaa` | `cisco_aaa.key` (TACACS+ shared secret), local user/enable passwords |
| ISE sync (`cisco_snmp`, `cisco_aaa`) | `ise_hostname`, `ise_username`, `ise_password`, `ise_verify`, `ise_port` |

## Running

```bash
# everything, one host, no changes
ansible-playbook -i <inventory> site_baseline.yml --limit <host> --check --diff

# one function
ansible-playbook -i <inventory> site_baseline.yml --tags snmp   --limit <host>
ansible-playbook -i <inventory> site_baseline.yml --tags aaa    --limit <host>
ansible-playbook -i <inventory> site_baseline.yml --tags syslog --limit <host>

# only the SNMP management ACL
ansible-playbook -i <inventory> snmp_acl_update.yml --limit <host>
```

### Tags

| Tag | Runs |
|---|---|
| `snmp` | `cisco_snmp` |
| `aaa` | `cisco_aaa` |
| `syslog` | `cisco_syslog` |
| `always` | `netbox_network_os` + `network_facts` (needed by every role; never skip it) |

### Suggested Tower job templates

One template per function is safer than one big template filtered by tags.

| Template | Playbook | Job tags | Notes |
|---|---|---|---|
| Cisco Baseline (all) | `site_baseline.yml` | | prompt on launch: Limit |
| Cisco SNMP | `site_baseline.yml` | `snmp` | |
| Cisco AAA | `site_baseline.yml` | `aaa` | AAA mistakes can lock devices out: require a Limit, restrict who can launch, keep a check-mode copy |
| Cisco Syslog | `site_baseline.yml` | `syslog` | |
| Cisco SNMP ACL refresh | `snmp_acl_update.yml` | | prompt on launch: Limit; updates devices in batches (`acl_update_batch`, default 25%) |

Make a "(check)" copy of each with run mode set to check for first use.

## How it fits together

1. **`netbox_network_os`** looks up the device by name in NetBox and sets `ansible_network_os` from its platform.
2. **`network_facts`** runs once per host and sets `network_platform`, `network_transport` (`netconf` or `cli`),
   `netbox_site_response`, and the management interface/VRF (`mgntINT`, `vrf_name`).
3. The function roles configure the device and use those facts.

### NETCONF first, SSH fallback

For IOS-XE and NX-OS, `network_facts` tests tcp/830 and opens a NETCONF session that reads one leaf from the
platform YANG model. If any step fails the host uses SSH and the reason is recorded. Override with
`network_transport_preference: auto | netconf | cli`.

NETCONF currently covers only **SNMP location** and the **SNMP management ACL**. Everything else (SNMPv3
users/communities, TACACS+ and AAA, syslog) is CLI: users' and TACACS+ secrets are stored hashed by the device
and cannot be read back, and the YANG paths for syslog/AAA structure still need validating against your
software versions. See `roles/network_facts/README.md`.

### NETCONF batch mode (opt-in)

Three ways a change reaches an IOS-XE / NX-OS device:

| Mode | How | When |
|---|---|---|
| CLI | `network_transport` = `cli` | NETCONF not usable, or `network_transport_preference: cli` |
| NETCONF per role | each role opens its own session and edit-config | default when `network_transport` = `netconf` |
| NETCONF batch | roles queue their XML; `netconf_batch_push` sends it all in one session | `network_netconf_batch_mode: true` |

Batch mode avoids datastore lock conflicts caused by several roles opening back-to-back sessions. Variables:

* `network_netconf_batch_mode` (default `false`, `group_vars/all.yml`): roles queue instead of pushing.
* `network_netconf_batch_payloads` (default `[]`): per-host queue of `{role, part, xml}` entries.
* `network_netconf_batch_dry_run` (default `false`): write the merged XML to
  `network_netconf_batch_dir` (default `./netconf_batch/<host>.xml`) and print it, without touching the device.
  SNMP passwords/keys are masked unless `network_netconf_batch_show_secrets: true`.

Supported today: `cisco_snmp` (core, location, ACL) and `cisco_syslog` (IOS). `netconf_batch_push` runs last in
`site_baseline.yml` and after the ACL task in `snmp_acl_update.yml`. It merges the fragments into one `<config>`
(by namespace and YANG list key), takes the lock once, sends one edit-config (candidate + commit when the device
supports it) and clears the queue. A conflict (two roles setting the same leaf differently, or both carrying
`nc:operation` on the same element) or a device rejection fails the host and names the contributing roles.
**CLI fallback on rejection** (`network_netconf_batch_cli_fallback`, default `true`): if the device rejects the
merged edit-config, the part(s) named in the error (`bad-element`) are applied over CLI by their role's CLI task
file and the rest is retried as one batch. If the error does not single out a part, each part is pushed on its
own and the ones that fail go to CLI. With `false` the host fails instead, naming the contributing roles. Each
queued entry carries its CLI task (`nb_cli_role` / `nb_cli_tasks` in `batch_queue.yml`); a part without one fails
the host. The CLI parts run when the batch role runs (end of the play), after the roles' other CLI work.

**Pre-validation** (`network_netconf_batch_prevalidate: true`): before a role queues its payload it is checked
against the device, and a role that fails is **not queued** and uses its CLI path instead:
1. *Schema check:* `network_facts` reads each YANG path the roles write (filters in
   `roles/network_facts/vars/main.yml`, `network_netconf_feature_filters`) once per host. A path the device does
   not know (e.g. `unknown-element` for `Cisco-IOS-XE-snmp` on some 9300 releases) marks that feature unsupported.
2. *Trial edit:* if the device advertises `:candidate`, the exact payload is edit-config'd into the candidate
   datastore with `check_mode` and discarded, which also checks the values. A lock held by another session
   does not count as a rejection (the schema check decides). Without `:candidate`, only step 1 runs.

`network_netconf_enable_candidate: true` (together with prevalidate) runs the `netconf_candidate_enable` role
right after `network_facts`: if an IOS-XE device lacks `:candidate` it sends `netconf-yang feature
candidate-datastore` over CLI and waits for NETCONF to return. **This changes the device**: the NETCONF process
restarts and every later NETCONF push goes to candidate + commit. It is not saved to startup, is skipped under
`--check`, and is off by default. Test it on one lab device first.

Add batch support to a role by queueing the exact payload it would send, then skipping the direct push:

```yaml
- name: Queue X for the NETCONF batch
  when: [network_transport == 'netconf', network_netconf_batch_mode | default(false) | bool]
  block:
    - name: Render X payload
      ansible.builtin.set_fact:
        myrole_x_xml: "{{ lookup('ansible.builtin.template', 'netconf/x.xml.j2') }}"
    - name: Validate and queue X payload
      ansible.builtin.include_role: {name: network_facts, tasks_from: batch_queue.yml}
      vars: {nb_role: myrole, nb_part: x, nb_feature: snmp, nb_xml: "{{ myrole_x_xml }}",
             nb_cli_role: myrole, nb_cli_tasks: x_cli.yml}   # nb_secret: true hides errors
    - name: Mark X done (queued)
      ansible.builtin.set_fact: {myrole_x_done: true}     # skips the CLI path
      when: network_netconf_batch_queued | bool
# ...and add `- not (network_netconf_batch_mode | default(false) | bool)` to the existing push block's `when`.
# x_cli.yml is the role's CLI path for X (the batch fallback). nb_feature is a key of network_netconf_feature_filters; add the YANG path filter there for a new feature.
```

Fragments must have `<config>` as root. If the role queues a keyed list whose first child leaf is not in
`KEY_NAMES` (`roles/netconf_batch_push/filter_plugins/netconf_merge.py`), add that name there.

Dry run: `ansible-playbook site_baseline.yml -l <host> -e network_netconf_batch_mode=true -e network_netconf_batch_dry_run=true`.
Merge unit tests: `python3 -m pytest roles/netconf_batch_push/tests`.

Lab test plan (same device, restore the same baseline before each run, then diff
`show running-config | section snmp-server|logging|ip access-list`): run A `-e network_transport_preference=cli`,
run B default, run C `-e network_netconf_batch_mode=true`. B and C must be identical (A should match too). Then
rerun C (no changes), run C with `--check --diff` (nothing applied), and check `show netconf-yang sessions` /
device logs show a single session for the push.

## NetBox data

* Devices need a **platform**. `netbox_network_os_map` (in `roles/netbox_network_os/defaults/main.yml`) maps
  platform slugs to `ansible_network_os`; add yours if a slug is missing.
* The site custom fields used: `SNMP_LOCATION` (SNMP), `syslog` (a JSON list of `{ip, port, protocol}`),
  `ISE_LOCATION` (AAA / ISE).
* IPs tagged `snmp_acl_allow` (configurable with `cisco_snmp.acl.tag`) become the SNMP management ACL.

## Safety behavior worth knowing

* The SNMP management ACL is **never** changed when NetBox returns no IPv4 addresses (or more than 1000); the host
  fails instead, because an empty IOS ACL denies all management access. On the CLI path ACL entries are pushed one at a
  time (large ACLs break `ios_config` when sent as one block).
* Cleanup of stale SNMP users/hosts (`cisco_snmp_cleanup`) and TACACS servers (`cisco_aaa_cleanup`) is **off** by default.
* Tasks that carry secrets use `no_log`; `cisco_aaa_debug: true` turns that off for troubleshooting.
* The telnet AAA path has no running-config diffing, so it always reports changed and saves with `write memory`.

## Validation

1. `--check --diff` on one IOS, one IOS-XE, one NX-OS (and one AireOS / telnet device if you have them).
2. Run each role twice; the second run should report no changes (except keys/passwords the device stores hashed, and the telnet path).
3. For NETCONF: run once with `network_transport_preference: netconf` and once with `cli`, and compare `show running-config`
   for the touched sections. A wrong YANG path makes the device return an error and the role falls back to CLI for that item.
4. ISE: confirm the device's TACACS key and SNMPv3 settings in ISE after a run.

## Origin

| Role | Replaces |
|---|---|
| `network_facts` | `netbox_getsite`, `get_mgnt_vrf`, `ansible_ios_get_mgnt_vrf`, `nxos_get_mgnt_vrf` |
| `cisco_snmp` | `ansible_nxos_snmp`, `Sapphire-Health/ansible-role-cisco-ios-snmp`, `mgnt_acl` |
| `cisco_aaa` | `ios_aaa`, `ios_aaa_telnet`, `nxos_aaa`, `airos_aaa` (Cisco AireOS) |
| `cisco_syslog` | `ios_syslog`, `ansible_nxos_syslog` |
| `netbox_network_os` | new |

The original GitHub repos are unchanged. Repointing `ansible-cisco-management/roles/requirements.yml` at this
repo and archiving the old repos are follow-ups once the roles are validated.
