#!/bin/bash
# Read-only lab check for the Wazuh manager. Changes nothing. Prints no passwords.
# Run on the manager as root:  sudo bash lab-facts.sh
section() { echo; echo "=== $1 ==="; }

section "Wazuh version and services"
/var/ossec/bin/wazuh-control info 2>&1
systemctl is-active wazuh-manager wazuh-indexer wazuh-dashboard filebeat 2>&1 | paste -sd' '
command -v docker >/dev/null && docker ps --format '{{.Names}}' 2>/dev/null

section "Machine"
. /etc/os-release && echo "$PRETTY_NAME"
uname -m
free -h | head -2
df -h / | tail -1

section "Python"
python3 --version 2>&1
/var/ossec/framework/python/bin/python3 --version 2>&1
ls /usr/bin/python3.1[0-9] 2>/dev/null

section "Agents"
/var/ossec/bin/agent_control -l 2>&1

section "Integrations"
ls -l /var/ossec/integrations
grep -c '<integration>' /var/ossec/etc/ossec.conf
ps -o user=,comm= -C wazuh-integratord 2>&1
id wazuh 2>&1

section "Active response and archives settings"
grep -n -A3 '<active-response>' /var/ossec/etc/ossec.conf | grep -v -i 'key\|pass' | head -20
grep -n '<logall\|<logall_json' /var/ossec/etc/ossec.conf

section "Sysmon in agent group config"
grep -rl -i sysmon /var/ossec/etc/shared/ 2>/dev/null || echo "no Sysmon channel in shared agent.conf"

section "Listening ports (indexer 9200, API 55000, dashboard 443)"
ss -ltn | awk 'NR==1 || /:9200 |:55000 |:443 |:1514 |:1515 /'

section "Internet from the manager"
for u in https://api.anthropic.com https://api.telegram.org https://www.virustotal.com https://api.abuseipdb.com; do
  printf '%s -> ' "$u"; curl -s -o /dev/null -m 8 -w '%{http_code}\n' "$u" || echo "no connection"
done

section "Last alert of level 10 or more (field names only check)"
python3 - <<'PY'
import json
last = None
try:
    with open("/var/ossec/logs/alerts/alerts.json", encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                a = json.loads(line)
            except ValueError:
                continue
            if int(a.get("rule", {}).get("level", 0)) >= 10:
                last = a
except OSError as e:
    print("cannot read alerts.json:", e)
if last is None:
    print("no alert of level 10 or more in today's alerts.json")
else:
    r = last.get("rule", {})
    print("rule", r.get("id"), "level", r.get("level"), "-", r.get("description"))
    print("groups:", r.get("groups"), "mitre:", r.get("mitre", {}).get("id"))
    print("agent:", last.get("agent", {}).get("name"))
    def keys(d, p=""):
        for k, v in d.items():
            if isinstance(v, dict):
                keys(v, p + k + ".")
            else:
                print("  field:", p + k)
    keys(last.get("data", {}), "data.")
PY
echo; echo "=== done ==="
