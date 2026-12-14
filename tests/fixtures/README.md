# Test fixtures

The alerts in `alerts/` are **synthetic**. They were written by hand for
offline tests. They are not copied from a real Wazuh manager.

- Host names start with `SYNTH-`, IPs are in the VirtualBox host-only range
  192.168.56.0/24, hashes are all zeros.
- Field names and rule ids (60122, 60204, 5712, 92057) follow Wazuh 4.x as
  commonly documented. **Check them against real alerts from your lab**
  (`/var/ossec/logs/alerts/alerts.json`) and update `socai/alert.py` if they differ.
- `injection_in_username.json` puts an instruction and a fake closing
  delimiter in `targetUserName`. It is kept for the prompt-injection
  milestone; in M1 it only checks that the delimiter is escaped.
