# Install on the Wazuh manager (Milestone 1)

Run these on the Wazuh manager VM, as a user with sudo. Copy this project
folder to the manager first (for example to `/tmp/soc-ai-lab`), then
`cd` into it.

Lines marked **(confirm for your version)** depend on your Wazuh or Linux
version. Check them before you rely on them.

## How the files are owned, and why

- Wazuh runs the integration as its own user, `wazuh` **(confirm for your
  version: older releases used `ossec`; check with `ps -o user= -C wazuh-integratord`)**.
- The worker runs as `soc-ai`.
- `wazuh` is added to the `soc-ai` group. That lets it write into
  `incoming/` and `tmp/` (mode 2770, group `soc-ai`, setgid so new files keep
  group `soc-ai`).
- `processing/`, `done/` and `failed/` are mode 0700, owner `soc-ai`. Wazuh
  cannot see alerts once the worker has taken them.
- The worker can move files out of `incoming/` because moving only needs
  write access to the folders, which `soc-ai` has as owner.

## Steps

1. **Back up the Wazuh config.**
   ```bash
   sudo cp -a /var/ossec/etc/ossec.conf /var/ossec/etc/ossec.conf.bak-$(date +%F)
   ```

2. **Create the user and group `soc-ai`.**
   ```bash
   sudo useradd --system --user-group --home-dir /var/lib/soc-ai --shell /usr/sbin/nologin soc-ai
   sudo usermod -aG soc-ai wazuh        # (confirm for your version: user name)
   ```

3. **Create the spool and state folders.**
   ```bash
   sudo install -d -o soc-ai -g soc-ai -m 0750 /var/spool/soc-ai
   sudo install -d -o soc-ai -g soc-ai -m 2770 /var/spool/soc-ai/incoming /var/spool/soc-ai/tmp
   sudo install -d -o soc-ai -g soc-ai -m 0700 /var/spool/soc-ai/processing /var/spool/soc-ai/done /var/spool/soc-ai/failed
   sudo install -d -o soc-ai -g soc-ai -m 0700 /var/lib/soc-ai
   ```

4. **Install Python 3.12 and the worker in its own venv.**
   ```bash
   sudo apt install -y python3.12 python3.12-venv   # (confirm for your distro)
   sudo mkdir -p /opt/soc-ai
   sudo cp -r . /opt/soc-ai/app
   sudo rm -rf /opt/soc-ai/app/.venv
   sudo python3.12 -m venv /opt/soc-ai/.venv
   sudo /opt/soc-ai/.venv/bin/pip install /opt/soc-ai/app
   /opt/soc-ai/.venv/bin/socai --help
   ```

5. **Create the secrets file** (root only, mode 600; systemd reads it as root).
   ```bash
   sudo install -d -o root -g root -m 0700 /etc/soc-ai
   sudo install -o root -g root -m 0600 .env.example /etc/soc-ai/env
   sudoedit /etc/soc-ai/env
   ```
   Fill in `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and `ANTHROPIC_API_KEY`
   (or the Ollama settings). For the first run, set `LLM_BACKEND=fake`: it
   costs nothing and proves the path end to end. Messages say FAKE.

6. **Test Telegram** as the `soc-ai` user with the env file:
   ```bash
   sudo systemd-run --uid=soc-ai --gid=soc-ai -p EnvironmentFile=/etc/soc-ai/env --wait --pipe \
       /opt/soc-ai/.venv/bin/socai telegram-test
   ```
   You should get one message in the chat.

7. **Install the integration script** (owner root, group wazuh, mode 750).
   ```bash
   sudo install -o root -g wazuh -m 0750 integration/custom-ai-triage integration/custom-ai-triage.py /var/ossec/integrations/
   ```
   **(confirm for your version: group name and that integrations live in `/var/ossec/integrations/`)**

8. **Add the integration block** from `deploy/ossec-integration.xml` inside
   `<ossec_config>` in `/var/ossec/etc/ossec.conf`. **(confirm for your version)**

9. **Restart Wazuh** and check it came back.
   ```bash
   sudo systemctl restart wazuh-manager
   sudo systemctl status wazuh-manager --no-pager
   sudo grep -i integrat /var/ossec/logs/ossec.log | tail
   ```

10. **Start the worker.**
    ```bash
    sudo cp deploy/soc-ai-worker.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now soc-ai-worker
    sudo journalctl -u soc-ai-worker -f
    ```

11. **Smoke test without an attack.** Run the integration by hand as Wazuh would:
    ```bash
    sudo -u wazuh /var/ossec/integrations/custom-ai-triage /opt/soc-ai/app/tests/fixtures/alerts/win_4625_bruteforce.json
    ls /var/spool/soc-ai/incoming     # empty again within a second or two
    ```
    A FAKE message should arrive in Telegram.

12. **Where to look when something is wrong.**
    - `/var/ossec/logs/integrations.log` and `/var/ossec/logs/ossec.log`
      (integratord errors). **(confirm for your version: integrations.log may
      only get detail with `integrator.debug=1` in
      `/var/ossec/etc/local_internal_options.conf`)**
    - `journalctl -u soc-ai-worker` (one JSON line per alert).
    - `/var/spool/soc-ai/failed/` (files the worker could not read).

13. **Switch to the real AI** when the smoke test works: set
    `LLM_BACKEND=claude` (or `ollama`) in `/etc/soc-ai/env`, then
    `sudo systemctl restart soc-ai-worker`.

## Undo

```bash
sudo systemctl disable --now soc-ai-worker
sudo cp -a /var/ossec/etc/ossec.conf.bak-YYYY-MM-DD /var/ossec/etc/ossec.conf
sudo systemctl restart wazuh-manager
sudo rm /var/ossec/integrations/custom-ai-triage /var/ossec/integrations/custom-ai-triage.py
```
