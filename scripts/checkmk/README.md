# Checkmk: servers that send their own data

Hospital servers only connect **out**, to `https://monitoring.intermedic.com` (443). Checkmk
never connects to them, so nothing has to be opened or forwarded at the hospital.

    server (every minute)  --HTTPS + own key-->  receiver.wsgi  -->  ~/var/agent_push/HOST
    Checkmk  --rule "Individual program call"-->  pushed_agent HOST  -->  services, alerts

## Add a server

1. On the Checkmk server, as the site user: `agent-push-add HOST PRIVATE_IP`
   (name and private IP as in the ticketing app's Monitored Servers).
2. Run the command it prints on the server, in PowerShell as administrator. It installs the
   Checkmk agent if needed, the RMAN backup check and the scheduled task "Checkmk push".
3. Its services appear in Checkmk within a few minutes.

New key for an existing host: `agent-push-key HOST` (the old key stops working).
On the server, `C:\Program Files\checkmk-push\last_result.txt` shows the last run, and
`checkmk_push.ps1 -Uninstall` removes the sender (not the Checkmk agent).

## Behaviour

- No data for 5 minutes: the host is DOWN, one ticket. A server that is off and a hospital
  without internet look the same.
- No ticket is opened before a server's first data.
- A key belongs to one host; data about other hosts (piggyback) is dropped.
- The folder "Hospitals" in Checkmk carries the rules this needs. Keep these hosts in it.

## Files

| File | Place on the Checkmk site |
|---|---|
| `server/push_agent.conf` | `~/etc/apache/conf.d/` |
| `server/receiver.wsgi` | `~/local/share/agent_push/` |
| `checkmk_push.ps1`, `rman_backup.ps1` | `~/local/share/agent_push/files/` (public, no secrets) |
| `server/pushed_agent`, `server/agent-push-*` | `~/local/bin/` |
| cron `*/2 * * * * $OMD_ROOT/local/bin/agent-push-discover` | `~/etc/cron.d/agent_push` |
