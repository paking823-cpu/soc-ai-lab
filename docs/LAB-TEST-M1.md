# Lab test, Milestone 1

Do this only in your own isolated lab (host-only network). Replace
`<WIN11_IP>` with the Windows 11 VM address. Install first: `deploy/install.md`.

## Before you start

- Windows 11: Wazuh agent connected (Wazuh dashboard shows it active),
  Sysmon running, audit policy logs failed logons (event 4625).
- RDP or SMB reachable from Kali (only on the lab network).
- Manager: `systemctl is-active soc-ai-worker wazuh-manager` shows two `active`.
- Telegram test passed (install step 6).
- Have a second terminal open on the manager:
  `sudo journalctl -u soc-ai-worker -f`

## Test 1: one brute force, one message

1. On Kali, make a small password list (10 wrong passwords):
   ```bash
   head -n 10 /usr/share/wordlists/rockyou.txt > /tmp/small.txt   # gunzip rockyou.txt.gz first if needed
   ```
2. Run one slow brute force (one thread):
   ```bash
   hydra -t 1 -l administrator -P /tmp/small.txt rdp://<WIN11_IP>
   # or SMB:
   hydra -t 1 -l administrator -P /tmp/small.txt smb://<WIN11_IP>
   ```
3. Expect on Windows: several Security event 4625 (logon failure).
4. Expect in Wazuh: rule 60122 (level 5, single failure) for each, then a
   brute force correlation rule at level 10, often 60204 "Multiple Windows
   Logon Failures". **Confirm the rule id and level in your Wazuh dashboard.**
   Only level 10 and above reaches the integration.
5. Expect in Telegram: one message for the level 10 alert, within about
   60 seconds, with severity, ATT&CK (T1110 family), next steps.
6. Check: `ls /var/spool/soc-ai/incoming /var/spool/soc-ai/processing` are empty.

## Test 2: storm (dedup)

1. Run the same hydra command 3 to 5 times in a row (same user, same source).
2. Expect: no new AI message for repeats inside 10 minutes. About 10
   minutes after the first message, one REPEATS message with the count.
3. The journal shows `"outcome": "dedup_repeat"` lines and only one
   `"llm_calls": 1` line per 10-minute window.

## Test 2b (optional): nmap scan

1. On Kali: `nmap -sS -T3 <WIN11_IP>`
2. A default Wazuh + Sysmon setup may raise no level 10 alert for a scan
   (it needs firewall logs or a network sensor). **Confirm in the Wazuh
   dashboard.** Write down what you see: no Telegram message is the expected
   result if no level 10 alert appears.

## Test 3: AI outage

1. Break the AI on purpose. Either:
   - put a wrong `ANTHROPIC_API_KEY` in `/etc/soc-ai/env`, then
     `sudo systemctl restart soc-ai-worker`; or
   - block outbound HTTPS to the AI only, for example
     `sudo iptables -I OUTPUT -p tcp --dport 443 -m owner --uid-owner soc-ai -j REJECT`
     (this also blocks Telegram for that user, so use the wrong-key method to
     test the AI alone).
2. Trigger a new alert (different user name, so dedup does not hide it):
   `hydra -t 1 -l testuser2 -P /tmp/small.txt rdp://<WIN11_IP>`
3. Expect: a message starting `AI triage unavailable:` with the alert facts.
4. Undo: restore the key (or `sudo iptables -D OUTPUT ...` the same rule), restart the worker.

## Test 4: Telegram outage

1. Block Telegram for the worker only:
   `sudo iptables -I OUTPUT -p tcp -d api.telegram.org --dport 443 -j REJECT`
   (iptables resolves the name once; confirm the rule matches with `sudo iptables -L OUTPUT -n`.)
2. Trigger a new alert (new user name). The journal shows `+queued`.
3. Remove the block: `sudo iptables -D OUTPUT -p tcp -d api.telegram.org --dport 443 -j REJECT`
4. Expect within about 5 minutes: the delayed message, then
   `NOTICE: 1 alert message(s) were delayed ...`.

## Pass criteria

- [ ] One Telegram message per distinct level 10+ alert, within about 60 s.
- [ ] A storm gives one AI message plus one REPEATS message with a count.
- [ ] AI outage gives a fallback message (`AI triage unavailable: ...`).
- [ ] Telegram outage gives the delayed messages plus the delayed notice.
- [ ] `incoming/` and `processing/` empty at the end; `failed/` empty.
- [ ] No API key or bot token in `journalctl -u soc-ai-worker` output
      (`sudo journalctl -u soc-ai-worker | grep -c "<first 10 chars of token>"` gives 0).
- [ ] Cost per alert in the journal (`cost_usd`) looks sane.

Write down the real rule ids, field names and timings you saw. Compare one
real alert from `/var/ossec/logs/alerts/alerts.json` with the synthetic
fixtures and tell Claude what differs.
