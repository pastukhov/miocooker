# miocooker · Xiaomi rice cooker → MQTT

[Русский](README.md) · **English**

A gateway for Xiaomi `chunmi.cooker.normal1–5` and `press1/press2` rice cookers. It reads the state over the local miIO protocol, starts programs and publishes everything to MQTT. Home Assistant picks up the device through MQTT Discovery; scripts in any language drive the cooker by publishing JSON to the command topic, and a web page with the state and the programs is there for people.

**Where the internet is not needed.** The token is obtained once: by a QR code from the Xiaomi Home account, or ready-made from another tool. After that the gateway only needs the local network to the cooker (UDP 54321) and an MQTT broker. The Xiaomi cloud plays no part while the gateway runs.

Verified on `chunmi.cooker.normal2` with Wi-Fi firmware 2.1.3. The `eh1`, `pre_cooker.eh1` and `k1pro1` models speak a different protocol and are not supported.

## First start

You need Linux with Docker, an MQTT broker and a phone with Mi Home signed into the account the cooker belongs to.

1. **Configuration.** The `local/` directory is excluded from Git and from the image.

   ```bash
   mkdir -p -m 700 local
   cp config.example.toml local/config.toml
   cp endpoints.env.example local/endpoints.env
   chmod 600 local/config.toml
   ```

   Fill `[mqtt]` in `local/config.toml`. `[cooker]` can stay empty.
2. **Token by QR code.** The cooker has to be plugged in and on the same network as the server. The internet is needed for this step.

   ```bash
   docker compose build
   docker compose run --rm tools login
   ```

   The command saves a QR code as **`local/login-qr.png`** and waits for about five minutes. Open the file on your computer and scan the code with Mi Home. Over SSH, copy the file from the server while the command waits.

   Once you confirm, the command saves the account credentials to `local/login.json` and the cookers of the account with their tokens to `local/devices.json`, both with mode `0600`, and removes the QR code. It then asks each cooker for its status over the local network, which proves the token and finds its address. Every cooker gets one line with its name, model, `did`, cloud region, address, MAC, token and the outcome, for example `token verified on the LAN` or `not found on the LAN`; the last line names `devices.json`.

   The token is printed masked; `--show-token` prints it in full.

   **A token you already have.** When the token comes from another tool such as [Xiaomi-cloud-tokens-extractor](https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor), set `ip`, `token` and `mac` in `[cooker]`; `devices.json` is then not read. The Mi Home app shows the address and MAC under network information.
3. **Run.**

   ```bash
   docker compose up -d
   docker compose logs -f
   ```

   The log shows `Web interface on http://localhost:8098`: the [web page](#web-interface) with the controls.

4. **Home Assistant.** Its MQTT integration must use the same broker with discovery enabled and the `homeassistant` prefix. The device appears on its own.

Stop with `docker compose down`. Other commands run through the same one-off service: `docker compose run --rm tools status`.

**On a server with Docker.** Copy the project together with `local/` to the server and run `sudo sh deploy/install.sh` there: the script moves the sources to `/opt/miocooker`, builds the image, installs the `miocooker.service` unit (Docker Compose under systemd) and starts it. To update, run the script again.

Without Docker the package installs with `pip install .`; [deploy/miocooker.service](deploy/miocooker.service) is a systemd example. For systemd run `miocooker login` as a regular user in a separate directory, then install `config.toml` and `devices.json` into `/etc/miocooker/` owned by `root:miocooker` with mode `0640`. The gateway needs `devices.json` only; `login.json` with the account token does not have to be copied to the server.

## Home Assistant

The gateway publishes one retained configuration `homeassistant/device/miocooker_<MAC>/config` with QoS 1, in the same format as `xiaomiqtt`. Entities are available only while the gateway is connected to the broker **and** the cooker answers polls (three failures in a row make them unavailable).

| Kind | Entities |
| --- | --- |
| Sensors | Mode, Program, Stage, Temperature (°C), Time left (min), Keeping warm for (min), Duration (min), Cooking started |
| Binary sensors | Cooking, Keep warm |
| Buttons | Start, one per program; Stop |

Entity names follow the `language` setting. A start button begins the program at once; there is no separate apply step.

## Web interface

The gateway serves one page with the cooker's state and its programs: **http://127.0.0.1:8098** on the machine running the container. The page refreshes itself every three seconds and fits a phone.

- The **dial** shows what matters: the bottom temperature while the cooker waits, the time left while it cooks, how long it has kept warm. The colour of the coil is the heat: copper at rest, orange while cooking, gold while keeping warm, a grey dotted line when the cooker does not answer.
- The **program** is chosen from one list. **Duration** shows the program's time; where the cooker lets it be changed (Congee, Cake, Yoghurt, Cooking, Keep warm and Reheat rice), the field takes a value within the program's range. One **Start** button begins what is chosen; **Stop** stops at once.
- Only the built-in programs start from the page. Raw profiles and arbitrary miIO commands stay with MQTT and the command line.
- The language of the page and the program names follow `language` and match what Home Assistant shows.

A command from the page takes the same road as one from `cooker/command`: in turn with the other commands, and its result is published to `cooker/result`.

By default the page is reachable from that machine only. To open it from a phone, set `host` in `[web]` to this computer's address on the home network, or to `0.0.0.0`, and open it by its IP address: names are refused as a protection against DNS rebinding. The page has neither a password nor encryption: anyone who reaches the port can start a program, so keep the port inside your home network. `enabled = false` switches the page off.

The HTTP API is what the page uses: `GET /api/state` returns the state and the programs, `POST /api/command` takes the body of a command as for `cooker/command`.

## MQTT

Topics for the base name `cooker`. A configured `[mqtt] topic_prefix` is prepended with a `/`.

| Topic | Format |
| --- | --- |
| `cooker/state` | JSON, retained. Published when something changes. |
| `cooker/status` | `{"status":"online"}` or `offline`, retained. A Last Will sets `offline` when the gateway dies. |
| `cooker/reachable` | `online` or `offline`: whether the cooker answers. |
| `cooker/command` | A JSON command, not retained. |
| `cooker/result` | JSON with the result of the last command, not retained. |

```bash
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"start","profile":"kuaizhu","request_id":"r1"}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"start","profile":"zhuzhou","minutes":120}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"stop"}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"status"}'
mosquitto_sub -t cooker/result -C 1
```

| Command field | Purpose |
| --- | --- |
| `action` | `start`, `stop` or `status`. `raw` only with `allow_raw = true`. |
| `profile` | A program id from the table below, for `start`. |
| `minutes` | An optional duration in minutes, within the range in the table below. For `start` with a built-in `profile`. |
| `profile_hex` | A profile of 228 or 242 hexadecimal characters. Only with `allow_raw = true`. |
| `request_id` | Optional label echoed back in `cooker/result`. |

The reply looks like `{"request_id":"r1","action":"start","ok":true,"error":null,"state":{…}}`. On failure `ok` is `false` and `state` may be `null`.

Fields of `cooker/state`:

| Field | Meaning |
| --- | --- |
| `mode`, `mode_label` | The mode: `waiting`, `running`, `autokeepwarm`, `precook` and others, with a label in the configured language. |
| `program`, `program_label` | Id and name of the selected program. |
| `stage`, `stage_state`, `stage_label` | The cooking stage: raw value, number and name. |
| `temperature` | While the cooker is busy, the last value of the recorded curve; otherwise the bottom temperature. `null` without data. |
| `remaining` | Minutes until the program ends. Only while cooking. |
| `keep_warm_minutes` | Minutes since cooking finished. Only while keeping warm. |
| `duration`, `delay` | Program length and delayed start in minutes. |
| `start_time`, `started_at` | Cooking start as `HH:MM` and as a full timestamp. |
| `cooking`, `keep_warm`, `finished` | State flags. |
| `updated_at` | Time of the last poll. |

## Python

Plain scripts get a blocking interface. Address and token come from the configuration.

```python
from miocooker.sync import connect

cooker = connect(config="local/config.toml")      # or connect("192.0.2.10", "token")
print(cooker.state()["mode_label"])
cooker.start("kuaizhu")
cooker.stop()
```

Inside `asyncio` use the async client.

```python
import asyncio

from miocooker import Cooker, read_state

async def main():
    cooker = Cooker("192.0.2.10", "token")
    print(await read_state(cooker, "en"))
    await cooker.start("kuaizhu")
    cooker.close()

asyncio.run(main())
```

A script in any language can publish to `cooker/command` and wait for `cooker/result` carrying its `request_id`; the start then goes through the same gateway.

## Command line

```bash
miocooker -c local/config.toml status          # state as JSON with the raw fields
miocooker -c local/config.toml programs        # available programs
miocooker -c local/config.toml start kuaizhu
miocooker -c local/config.toml start zhuzhou --minutes 120
miocooker -c local/config.toml stop
miocooker -c local/config.toml temp-history    # temperatures recorded while cooking
miocooker -c local/config.toml info            # model, firmware, MAC
miocooker -c local/config.toml login           # sign in to Xiaomi Home by QR code; tokens go to devices.json
miocooker discover                             # miIO devices on the LAN; needs no config
miocooker -c local/config.toml mqtt            # the gateway
miocooker -c local/config.toml raw get_prop '["menu"]'   # only with allow_raw = true
```

## Programs

The ids are the same for every model. Quick rice exists on `press1/press2` only.

| Id | Program | What it does |
| --- | --- | --- |
| `jingzhu` | Rice | 60 minutes |
| `kuaizhu` | Quick rice | 40 minutes |
| `zhuzhou` | Congee | 40 minutes to 4 hours |
| `baowen` | Keep warm | holds 73 °C, from 1 minute to 24 hours |
| `cake` | Cake | baking, 40–60 minutes |
| `yoghurt` | Yoghurt | 6–12 hours |
| `refan` | Reheat rice | 90 °C, 25–35 minutes |
| `cooking` | Cooking | 100 °C, steaming included, 10–60 minutes |
| `sweet_rice` | Glutinous rice | 70 minutes (75 on `press1/press2`) |
| `quick_rice` | Express rice | 30 minutes |

The times come from the headers of the factory profiles. The rice programs are fixed; for the others the Mi Home app picks a time within the range given, and `minutes` does the same.

## Configuration

Environment variables override the TOML file and are read from `local/endpoints.env`. Recreate the container after editing them.

| Variable | Purpose |
| --- | --- |
| `MIOCOOKER_COOKER_IP`, `MIOCOOKER_COOKER_TOKEN` | Cooker address and token instead of `[cooker]`. |
| `MIOCOOKER_MQTT_HOST`, `MIOCOOKER_MQTT_PORT`, `MIOCOOKER_MQTT_TLS` | Broker address, port and TLS (`true` or `false`). |
| `MIOCOOKER_MQTT_USERNAME`, `MIOCOOKER_MQTT_PASSWORD` | Broker authentication. |

The TOML settings are described in [config.example.toml](config.example.toml): `name`, `language` (`ru` or `en`), poll intervals, `allow_raw`, `[xiaomi]`, `[cooker]`, `[mqtt]`, `[web]`.

`[xiaomi]` names the two files `miocooker login` writes: `credentials` (the account sign-in, `login.json`) and `devices` (the cookers with their tokens, `devices.json`). Relative names count from the configuration file. A `[cooker]` section without `ip` and `token` takes the cooker from `devices.json`; with several cookers choose one with `did`. The cloud region is read from the redirect that follows the sign-in; there is nothing to configure.

`allow_raw = true` unlocks two things: starting an arbitrary hex profile and any miIO command through `{"action":"raw","method":…,"params":[…]}`. An invalid profile or command can change the cooker's settings, so both stay closed by default.

## Limitations

- The cooker and the gateway must share an L2 segment: miIO uses UDP port 54321, hence `network_mode: host` in compose.
- After `login` the model and MAC come from `devices.json`. With a token set by hand the gateway takes the MAC from the cooker's reply or from the ARP table. When the cooker is offline at startup the gateway exits with an error and is restarted, so setting the MAC is the safer choice.
- `local/login.json` and `local/devices.json` hold the tokens of the account and of the cookers. The `local/` directory is excluded from Git; do not copy these files anywhere others can read them.
- The QR sign-in is the only step that needs the internet and the Xiaomi cloud. A repeated `miocooker login` reuses the saved `login.json` while Xiaomi accepts it and shows a QR code again otherwise.
- Commands on `cooker/command` run without confirmation. Allow publishing to that topic only to trusted clients through the broker's ACL.
- The web page is protected only by listening on `127.0.0.1`. With `host = "0.0.0.0"` anyone who reaches the port can start a program: the page has no password and no encryption.
- A busy cooker often does not answer `miio.info`. The gateway copes: the model comes from the configuration, the MAC from the configuration or the ARP table, and `miio.info` is retried every 10 minutes until it succeeds.
- Firmware 2.1.3 returns no temperature history while keeping warm, so the temperature sensor reads unknown.
- Custom temperature curves and delayed start are not supported; a profile taken from the app can be sent as `profile_hex`. The duration is changed the way Mi Home changes it: two time bytes in the header of the factory profile are rewritten and the checksum is computed again. This has not been verified on the device yet: start a program with another duration and compare the time on the display.
- The gateway cannot tell whether the lid is open or whether there is food inside. Starting a program heats the appliance.

## Development

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m pytest
```

When python-miio is installed, `tests/test_protocol.py` compares request frames with it byte for byte. The tests run a local emulation of the Xiaomi services ([tests/fake_xiaomi.py](tests/fake_xiaomi.py)) and never leave the loopback interface. [GPL-3.0 license](LICENSE) · [Protocol and profile sources](NOTICE)
