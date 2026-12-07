# miocooker · Xiaomi rice cooker → MQTT

[Русский](README.md) · **English**

A gateway for Xiaomi `chunmi.cooker.normal1–5` and `press1/press2` rice cookers. It reads the state over the local miIO protocol, starts programs and publishes everything to MQTT. Home Assistant picks up the device through MQTT Discovery; scripts in any language drive the cooker by publishing JSON to the command topic, and a web page with the state and the programs is there for people. The same road starts a **sous-vide** hold: the cooker keeps the water at a set temperature and stops by itself on its timer.

**Where the internet is not needed.** The token is obtained once: by a QR code from the Xiaomi Home account, shown by the gateway's web page or by `miocooker login`, or ready-made from another tool. After that the gateway only needs the local network to the cooker (UDP 54321) and an MQTT broker. The Xiaomi cloud plays no part while the gateway runs.

Verified on `chunmi.cooker.normal2` with Wi-Fi firmware 2.1.3. The `eh1`, `pre_cooker.eh1` and `k1pro1` models speak a different protocol and are not supported.

**Yandex Smart Home.** The separate `miocooker-alice` adapter exposes the cooker
as `devices.types.cooking.multicooker` through a private Yandex integration,
using the gateway's local HTTP API. It provides OAuth, an explicit program
allowlist, separate selection/start/stop operations, availability handling and
state callbacks. Home Assistant and ESPHome are not required; the existing
gateway still needs its MQTT broker. Remote starts are disabled by default.
See the [setup guide, limitations and simulated-device tests](docs/alice.md)
(Russian) and [example configuration](alice.example.toml).
Run the gateway and adapter in the same Compose project with
`docker compose up -d --build`, after preparing `local-alice/` and credentials
as described in the [Compose setup](docs/alice.md#4-docker-compose) (Russian).
Keenetic/KeenDNS terminates HTTPS; both services' ports are published on every
address of the server, and only the adapter's is reached through KeenDNS.

## First start

The Compose project starts both the gateway and the Alice adapter. Prepare
`local-alice/alice.toml`, `alice.env` and `state/` using the
[Compose instructions](docs/alice.md#4-docker-compose) before starting it.
When migrating an existing adapter, move its state only while it is stopped.

You need Linux with Docker, an MQTT broker and a phone with Mi Home signed into the account the cooker belongs to.

1. **Configuration.** The `local/` directory is excluded from Git and from the image.

   ```bash
   mkdir -p -m 700 local
   cp config.example.toml local/config.toml
   cp endpoints.env.example local/endpoints.env
   chmod 600 local/config.toml
   ```

   Fill `[mqtt]` in `local/config.toml`. `[cooker]` can stay empty.
2. **Token by QR code, from the page.** The cooker has to be plugged in and on the same network as the server. The internet is needed for this step.

   ```bash
   docker compose build
   docker compose up -d
   ```

   Without a token the gateway starts with the setup: open the [web page](#web-interface) — **http://127.0.0.1:8098** on the machine running the container, or from another computer through a tunnel `ssh -L 8098:127.0.0.1:8098 server` — and scan the QR code on it with Mi Home on your phone. A code lives for about a minute and a half and is replaced by itself; when nobody scans it for five minutes, the page offers to show the code again.

   Once it is scanned, the gateway saves the account credentials to `local/login.json` and the cookers of the account with their tokens to `local/devices.json`, both with mode `0600`, and asks each supported cooker for its status over the local network, which proves the token and finds its address. The page then says `Cooker «…» found. The gateway is restarting…`; the gateway exits and Docker brings it back with the token, and the page becomes the page with the controls.

   When the cooker does not answer (switched off or on another network), the page names it and offers `Try again`: another round needs no new scan. When several cookers qualify, the page lists them with their `did`: name one with `did` in `[cooker]` and run `docker compose restart miocooker`.

   **A token you already have.** When the token comes from another tool such as [Xiaomi-cloud-tokens-extractor](https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor), set `ip`, `token` and `mac` in `[cooker]`; `devices.json` is then not read. The Mi Home app shows the address and MAC under network information.

   **From the command line.** `docker compose run --rm tools login` does the same before the gateway runs, page or no page. The command saves a QR code as **`local/login-qr.png`** and waits for up to five minutes (`--qr-wait` changes that). A code lives for about a minute and a half: when it expires, the command saves a new one to the same file and says so on the terminal. Open the file on your computer and scan the code with Mi Home. Over SSH, copy the file from the server while the command waits, and again after each message about a new code. Every cooker gets one line with its name, model, `did`, cloud region, address, MAC, token and the outcome, for example `token verified on the LAN` or `not found on the LAN`; the last line names `devices.json`. The token is printed masked; `--show-token` prints it in full. The QR code is removed at the end.
3. **Run.** After the setup the gateway already runs. Read `docker compose logs -f`: the log shows `Web interface on http://localhost:8098`, the [web page](#web-interface) with the controls.

4. **Home Assistant.** Its MQTT integration must use the same broker with discovery enabled and the `homeassistant` prefix. The device appears on its own.

Stop with `docker compose down`. Other commands run through the same one-off service: `docker compose run --rm tools status`.

**On a server with Docker.** Copy the project together with the `local/` and `local-alice/` configuration to the server and run `sudo sh deploy/install.sh` there: the script moves the sources to `/opt/miocooker`, builds the image, installs the `miocooker.service` unit (Docker Compose under systemd) and starts both services. Existing configuration and adapter state are preserved. When migrating, move a working state directory separately while the adapter is stopped. To update, run the script again.

Without Docker the package installs with `pip install .`; [deploy/miocooker.service](deploy/miocooker.service) is a systemd example. The sign-in from the page works here too: the unit lets the gateway write to `/etc/miocooker`, where `login.json`, `devices.json` and `settings.json` (the auto keep warm setting, written by the page) appear, so the directory has to belong to the user `miocooker`. When the sign-in is done another way, run `miocooker login` as a regular user in a separate directory, then install `config.toml` and `devices.json` into `/etc/miocooker/` owned by `root:miocooker` with mode `0640`. The gateway needs `devices.json` only; `login.json` with the account token does not have to be copied to the server.

## Home Assistant

The gateway publishes one retained configuration `homeassistant/device/miocooker_<MAC>/config` with QoS 1, in the same format as `xiaomiqtt`. Entities are available only while the gateway is connected to the broker **and** the cooker answers polls (three failures in a row make them unavailable).

| Kind | Entities |
| --- | --- |
| Sensors | Mode, Program, Stage, Temperature (°C), Target (°C), Time left (min), Keeping warm for (min), Duration (min), Cooking started |
| Binary sensors | Cooking, Keep warm |
| Switches | Auto keep warm |
| Buttons | Start, one per program; Stop |

Entity names follow the `language` setting. A start button begins the program at once; there is no separate apply step. Sous-vide and a delayed start have no entities of their own: they begin with a command published to `cooker/command` (in Home Assistant, the MQTT publish action: `hold` for sous-vide, `start` with a `delay` for a later start), and the Target sensor shows the temperature asked for while a hold runs. The Auto keep warm switch is the same saved setting as the After cooking field on the page: while it is on, the programs that can end in the cooker keeping the dish warm (see [Auto keep warm](#auto-keep-warm)).

## Web interface

The gateway serves one page with the cooker's state and its programs: **http://127.0.0.1:8098** on the machine running the container. The page refreshes itself every three seconds and fits a phone.

- The **dial** shows what matters: the bottom temperature while the cooker waits, the time left while it cooks, how long it has kept warm. The colour of the coil is the heat: copper at rest, orange while cooking, gold while keeping warm, a grey dotted line when the cooker does not answer.
- The **program** is chosen from one list, and a short description of the chosen one stands under it: what dish the program is for and how it differs from a similar one. **Duration** shows the program's time; where the cooker lets it be changed (Congee, Cake, Yoghurt, Soup, Keep warm and Reheat rice), the field takes a value within the program's range. The programs the cooker can schedule have one more field, **Start in**: the minutes until the start, empty for now; the time the dish is ready is shown under it. The programs that can end in keep-warm have one more field, **After cooking**: keep warm or do not keep warm. It is one saved setting of the gateway, not a parameter of a single start; see [Auto keep warm](#auto-keep-warm). One **Start** button begins what is chosen; **Stop** stops at once.
- **Sous-vide** is the last item of the same list: the cooker keeps the water at a set temperature for a set time. Besides the duration it has a **Temperature** field. While the hold runs, the line under the dial names the target and the bottom temperature; see [Sous-vide](#sous-vide).
- The **recipe** stands under the buttons: the dish of the chosen program, its ingredients in grams and millilitres for the bowl of your cooker, and the steps. The amounts are written for a 3-litre bowl and follow the volume set by `bowl_litres`; what is counted, and the water that eggs or pasta boil in, do not change. The cup is the measuring cup that came with the cooker (160 g of rice). On the side of the bowl numbered 1 to 5, water for rice goes up to the line of as many cups (the left scale for short-grain rice, the right one for long-grain); on the other side, beside the drop, is the porridge scale; under a steam basket the water stays below the “2” line. The recipes are written for the programs and have not been cooked on the cooker yet.
- Only the built-in programs start from the page. Raw profiles and arbitrary miIO commands stay with MQTT and the command line.
- The language of the page and the program names follow `language` and match what Home Assistant shows.

A command from the page takes the same road as one from `cooker/command`: in turn with the other commands, and its result is published to `cooker/result`.

**Setup without a token.** While the gateway has neither the address nor the token of the cooker — on the first start, or when the cooker was off during the sign-in — the page shows the setup instead of the controls: a QR code to sign in to Xiaomi Home, then the outcome of the search for the cooker and a button to try again. Commands are not accepted in this mode, and the gateway does not connect to MQTT.

Under Compose the page is published on every address of the machine, so from a phone it is opened by the machine's IP address: names are refused as a protection against DNS rebinding. The page has neither a password nor encryption: anyone who reaches the port can start a program, and while no cooker is configured can sign the gateway in to their own Xiaomi account and bind it to their own cooker; so keep the port inside your home network. `enabled = false` switches the page off. Without Compose the page listens on every address as well; `host` in `[web]` names one.

The HTTP API is what the page uses: `GET /api/state` returns the state and the programs, `GET /api/recipes` the dish of each program in its amounts for the bowl, `GET /metrics` the gateway's numbers (see [«Metrics»](#metrics)), `POST /api/command` takes the body of a command as for `cooker/command`. In the setup `GET /api/state` also carries a `setup` field (the phase, the cookers of the account without tokens, the text of an error), `GET /api/setup/code` is the PNG of the code and `POST /api/setup` with the body `{}` asks for another round; the two routes do not exist otherwise.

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
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"start","profile":"kuaizhu","delay":120}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"hold","temperature":60,"minutes":90}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"start","profile":"cooking","auto_keep_warm":false}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"settings","auto_keep_warm":false}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"stop"}'
mosquitto_pub -h mqtt.example.net -t cooker/command -m '{"action":"status"}'
mosquitto_sub -t cooker/result -C 1
```

| Command field | Purpose |
| --- | --- |
| `action` | `start`, `stop`, `status`, `hold` (sous-vide) or `settings` (a setting of the gateway). `raw` only with `allow_raw = true`. |
| `profile` | A program id from the table below, for `start`. |
| `minutes` | The duration in minutes. For `start` with a built-in `profile` it is optional, within the range in the table below; for `hold` it is required. |
| `delay` | How many minutes to put the start off. For `start`, optional; only for the programs of [Delayed start](#delayed-start). |
| `auto_keep_warm` | Whether to keep the dish warm after the program: `true` or `false`. For `start`, optional and counted for that start alone, only for the programs of [Auto keep warm](#auto-keep-warm). For `settings`, the only field: it changes the saved setting of the gateway. |
| `temperature` | The water temperature in °C. For `hold`. |
| `profile_hex` | A profile of 228 or 242 hexadecimal characters. Only with `allow_raw = true`. |
| `request_id` | Optional label echoed back in `cooker/result`. |

The reply looks like `{"request_id":"r1","action":"start","ok":true,"error":null,"state":{…}}`. On failure `ok` is `false` and `state` may be `null`. After a `start` that keeps warm or not, and after `settings`, the reply carries an `auto_keep_warm` field with the value the gateway went by; for `settings` `state` is always `null`, since the cooker is not asked about that command, and the changed state is published to `cooker/state` at once.

Fields of `cooker/state`:

| Field | Meaning |
| --- | --- |
| `mode`, `mode_label` | The mode: `waiting`, `running`, `autokeepwarm`, `precook` and others, with a label in the configured language. |
| `program`, `program_label` | Id and name of the selected program. |
| `stage`, `stage_state`, `stage_label` | The cooking stage: raw value, number and name. |
| `temperature` | The bottom temperature as the cooker's sensor reports it: a live reading while it cooks or holds water, and what the cooker itself shows while it waits or keeps warm. During a sous-vide hold the sensor reads below the water. `null` without data. |
| `target` | The water temperature a hold keeps, in °C. Only while a hold started through the gateway runs. |
| `remaining` | Minutes until the program ends. Only while cooking, not while waiting for a scheduled start. |
| `keep_warm_minutes` | Minutes since cooking finished. Only while keeping warm. |
| `duration` | Program length in minutes. |
| `delay`, `ready_time` | Minutes left until a scheduled start and the time the dish will be ready, `HH:MM`. Only in the mode `precook`. |
| `start_time`, `started_at` | Cooking start as `HH:MM` and as a full timestamp. |
| `cooking`, `keep_warm`, `finished` | State flags. |
| `auto_keep_warm` | The saved auto keep warm setting: `true` or `false`. In every state from the first one on; `cooker/state` is published when the setting changes too. |
| `updated_at` | Time of the last poll. |

## Python

Plain scripts get a blocking interface. Address and token come from the configuration.

```python
from miocooker.sync import connect

cooker = connect(config="local/config.toml")      # or connect("192.0.2.10", "token")
print(cooker.state()["mode_label"])
cooker.start("kuaizhu")
cooker.start("cooking", auto_keep_warm=False)  # to cook and stop, with no keep-warm after
cooker.hold(63, 90)  # sous-vide: the bottom sensor at 63 °C (about 71 °C in the water)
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
    await cooker.start("zhuzhou", 120, delay=60)  # congee for two hours, to begin in an hour
    await cooker.start("cooking", auto_keep_warm=False)  # with no keep-warm after
    await cooker.hold(63, 90)  # sous-vide: the bottom sensor at 63 °C (about 71 °C in the water)
    cooker.close()

asyncio.run(main())
```

The saved auto keep warm setting does not reach the Python interface: without `auto_keep_warm` a program goes with the choice its profile carries.

A script in any language can publish to `cooker/command` and wait for `cooker/result` carrying its `request_id`; the start then goes through the same gateway.

## Command line

```bash
miocooker -c local/config.toml status          # state as JSON with the raw fields
miocooker -c local/config.toml programs        # available programs
miocooker -c local/config.toml start kuaizhu
miocooker -c local/config.toml start zhuzhou --minutes 120
miocooker -c local/config.toml start kuaizhu --delay 120   # to begin in two hours
miocooker -c local/config.toml start kuaizhu --no-auto-keep-warm   # no keep-warm after, this start only
miocooker -c local/config.toml hold --temperature 60 --minutes 90  # sous-vide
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
| `cooking` | Soup | 100 °C, steaming included, 10–60 minutes |
| `sweet_rice` | Glutinous rice | 70 minutes (75 on `press1/press2`) |
| `quick_rice` | Express rice | 30 minutes |

The times come from the headers of the factory profiles. The rice programs are fixed; for the others the Mi Home app picks a time within the range given, and `minutes` does the same. Sous-vide is neither a factory program nor an id for `start`: it is a separate command, described in [Sous-vide](#sous-vide). Both rice programs, congee, glutinous rice, reheated rice and cooking can end in the cooker keeping the dish warm for up to 24 hours more: see [Auto keep warm](#auto-keep-warm).

## Delayed start

Both rice programs, congee, reheated rice, cooking (express rice on `press1/press2` instead of it) and glutinous rice can be started later: `{"action":"start","profile":"zhuzhou","delay":120}` in `cooker/command`, `miocooker start zhuzhou --delay 120`, or the **Start in** field on the page. `delay` is a whole number of minutes until the start; the duration is set as usual (`minutes`). Cake, yoghurt and keeping warm cannot be put off: their factory profiles lack the flag through which the Mi Home app offers it.

**How it works.** The Mi Home app and the cooker take a delayed start as a time to be ready: the header of the profile carries the hours and minutes of the day when the dish is to be done (two bytes after the program time, with the top bit as the switch), and the cooker begins by itself one program duration before that moment. miocooker computes that time from its own clock, so the clock has to be right; the start never comes earlier than asked, but may come a minute later. A time of day that has passed is the next day's, on the cooker as in the Mi Home app, so congee can be set in the evening for the morning. The delay and the program together have to fit in a day: a longer one the cooker would take for a short one, and such a command is refused.

**What is verified** on `chunmi.cooker.normal2` (3 December 2026, water in the pot): the cooker went into the mode "Scheduled" and switched on by itself at the minute computed (its clock runs about 40 seconds ahead of the gateway's, so the start fell in the same minute, a little before the computed second); Stop cancels the wait; a ready time that had already passed did not start it at once — it kept waiting for the next day. While the cooker waits, `delay` in the state is the minutes until the start and `ready_time` the time to be ready. Remember that the cooker switches on by itself, perhaps when nobody is around: there has to be something to cook in the pot.

## Auto keep warm

The cooker can end both rice programs, congee, cooking, glutinous rice and reheated rice — and Express rice on `press1/press2` — by keeping the dish warm for up to 24 hours more. In Mi Home that is the switch "Automatically keep warm" on the start screen. Cake, Yoghurt and Keep warm cannot do it, and sous-vide stops by itself.

**On the page** such programs have an **After cooking** field: keep warm or do not keep warm. It is one setting of the gateway for every program, and it is on by default. A change is saved at once: the field is not reset when another program is chosen, and it stays the same after the page is reloaded and the gateway restarted. While the cooker cooks, the field is hidden. What the field shows is what goes with the start. The setting can be changed while the cooker does not answer, too: it lives in the gateway, not in the cooker.

**Over MQTT** the setting is changed by `{"action":"settings","auto_keep_warm":false}` on `cooker/command`; the updated state with its `auto_keep_warm` field is published to `cooker/state` at once. The `auto_keep_warm` field of a `start` command counts for that start alone: `{"action":"start","profile":"cooking","auto_keep_warm":false}`. For a program that cannot keep warm the field is an error whatever its value; by itself the setting simply does not apply to such programs.

**In Home Assistant** it is the Auto keep warm switch. **On the command line** it is flags for one start: `miocooker start kuaizhu --no-auto-keep-warm` or `--auto-keep-warm`; without a flag the saved setting applies.

**What changes.** The factory profiles carry the choice already: keep-warm is on for Rice, Quick rice (`kuaizhu`), Congee and Glutinous rice, and off for Reheat rice and Soup. miocooker used to send the profiles as they are, so the last two programs stopped. Now, as in Mi Home, the setting is on by default: reheated rice and cooking end in keep-warm too, until it is switched off. So with the default setting the cooker does not cool down by itself after these programs: the dish may be kept warm for up to a day.

**How it works.** Two bits of the profile header are responsible. Byte 2 says whether the program may end in keep-warm at all: the Mi Home app reads it to decide whether to show its switch, and so does the gateway. Byte 10 says whether keep-warm is on in this profile: the app sets or clears it, and the gateway does the same before sending, computing the checksum again. The choice combines with another duration and with a delayed start. **The cooker remembers the choice of its rice programs.** For Rice, Quick rice (`kuaizhu`), Congee and the favorite recipe the Mi Home app takes the state of its switch from the cooker's memory, and the cooker writes there what the program was cooked with, a start through miocooker included. So for these programs the switch in Mi Home shows what miocooker went by at the last start. For the other programs Mi Home keeps the choice of its own.

**Where it is stored.** In `local/settings.json` next to the configuration (`/config/settings.json` in the container): `{"auto_keep_warm": false}`. The file appears on the first change; another path is set with `settings_file` in the configuration. Without the file, and with an unreadable one, the setting counts as on.

**What is verified.** Both bits and their meaning were read in the Mi Home rice cooker plugin and in the factory profiles; the field on the page, the commands, the settings file and the Home Assistant discovery are covered by tests over a stub. On the device (`chunmi.cooker.normal2`, 4 December 2026, water in the pot): with the bit cleared, Quick rice (`kuaizhu`) cooked for 43 minutes and stopped without keep-warm, although its factory profile has keep-warm on; with the bit set, a ten-minute Cooking went into keep-warm (stopped at once), although its factory profile has it off. The same run showed the cooker remembering the choice: after Quick rice without keep-warm its memory said "off" for that program. **Not verified:** that a start with keep-warm on puts that memory back (expected to), that the favorite recipe behaves the same, and other models.

## Sous-vide

The cooker keeps the water at a set temperature for a set time and stops by itself, with no keep-warm afterwards. It starts from the page (Sous-vide in the same list of programs), with `{"action":"hold","temperature":60,"minutes":90}` on `cooker/command`, or with `miocooker hold --temperature 60 --minutes 90`. The temperature set is that of the water, 32 to 97 °C with the default sensor correction (see below), the time from 1 minute to 12 hours. On the page the fields are filled in for the program's dish, sous-vide eggs: 63 °C and 1 hour 30 minutes.

**The time counts from the start, and the water heats slowly.** The bottom sensor reaches its band within a minute or two whatever the water is, and says nothing about the water. In the one heat-up that was measured (probe in the water) the water went from 47 to 62 °C in a quarter of an hour, slower the closer it came: 1.6 °C a minute at first and 0.5 near the end. By that law, cold water from the tap takes about half an hour to reach 60 °C — a calculation: with a gap of more than 21 °C the heat-up was not measured. So put the food in once the water is there (the sensor will not tell you; a thermometer will), or add the heating time to the recipe's: for cold tap water and a target near 60 °C, about 40 minutes.

**From cold water** the hold ran once (4 December 2026: two eggs in cold water at 63 °C, two holds in a row, 60 and 40 minutes, no thermometer): the sensor held its band as it does on warm water. The egg taken out 65 minutes after the start was half set — by the look of it, the water was about 61–64 °C, where the conversion gives 62.8 °C.

**How it works.** The cooker has no constant-temperature mode of its own. The gateway sends the factory Yoghurt program with its thermostat band (39–40 °C) moved to the temperature asked for, the heater power raised and the time written into the header; the checksum is computed again. So the cooker itself and Mi Home show Yoghurt, and miocooker shows Sous-vide while a hold it started runs.

**The sensor correction.** The cooker has one sensor, in the bottom of the pot, and in a hold it reads *below* the water: the heater switches on and off under it, and the heat passes through the bottom into the water; the hotter the water, the wider the gap. On 4 December 2026 the gateway was compared with a thermometer (probe in the water, a little more than half a pot of water, lid closed): with the sensor band at 55, 59, 63 and 68 °C the water held at 61.3, 66.8, 70.8 and 77.2 °C, that is water ≈ 1.18 × the sensor's mean reading − 4.4 (scatter ±0.5 °C). So for a water temperature T asked for, the gateway keeps the sensor at the band (`sensor_target` in the command's result) round(`sensor_slope` × T + `sensor_intercept`); by default 0.846 and 2.86: 50 → 45, 60 → 54, 70 → 62, 80 → 71 °C. Both are set in `[cooker]`. The band is a whole number, so the water comes out within 0.6 °C of what was asked for. Compare the water with a thermometer of your own: a degree warmer than asked for, lower `sensor_intercept` by 1; colder, raise it. In the state, `target` is the water temperature asked for and `temperature` the sensor's, which in a hold is below the water. Before this comparison there was a `sensor_offset` setting (the sensor 3 °C above the water, from one observation without a thermometer) and the water ran 8–14 °C too warm; it is no longer read, remove it.

**Verified** on `chunmi.cooker.normal2` with Wi-Fi firmware 2.1.3 (3 December 2026, water in the pot without food): with the sensor band at 55, 60 and 70 °C, the bottom sensor stayed within −1 to +2 °C; a three-minute hold ended by itself, without keep-warm; Stop ends a hold at once. With the factory heater power of the Yoghurt program the water never reached the target. On 4 December 2026 the sensor correction was measured against a thermometer: four holds with the sensor band at 55 to 68 °C fell on one line with a scatter of ±0.5 °C (see The sensor correction). The conversion by that line has not yet been compared with a thermometer on the device.

**Not verified:** the water temperature of a start from cold water, never measured with a thermometer (only the look of the egg above speaks of it), and other models. The sensor correction was measured on one cooker, with a little more than half a pot of water, the lid closed and the water from 61 to 77 °C: outside that interval the line is extrapolated, and it most likely depends on the amount of water and on the room temperature, which was not tried. `press1/press2` keep another packet layout, so they are not offered Sous-vide; the other `normal*` models have the same Yoghurt packet and the hold should work there, but it was not tried on the device. Like any program, sous-vide heats the appliance, here for hours: never start it without water.

## Metrics

The gateway and the Alice adapter tell what happens to them in Prometheus' format — `GET /metrics`, with no new dependency. Label values come from fixed sets in the code: a request id, a token or a request's own path never becomes a metric. The counters start again whenever a service does.

- **The gateway** — on the page's port: `http://<address>:8098/metrics`. With the page switched off in `[web]`, the gateway has no metrics either.
- **The Alice adapter** — on its own port, to whoever knows the token: `MIOCOOKER_ALICE_METRICS_TOKEN` in `local-alice/alice.env` (`[metrics]` in `alice.toml` names the variable). Without the token there is no route; with another token the answer is the one of a path that does not exist. It is so because that port is published to the internet through a reverse proxy and the container has one port: with a second one, discovery by labels yields spare targets.

**Cooking**

| Metric | What it tells |
| --- | --- |
| `miocooker_state` | The cooker now: 0 idle, 1 a scheduled start, 2 cooking, 3 keeping the dish warm. |
| `miocooker_cooker_reachable` | 1 while the cooker answers; 0 after three polls without an answer in a row. |
| `miocooker_temperature_celsius`, `miocooker_target_temperature_celsius` | The temperature the page shows, and the water temperature of a hold that runs. |
| `miocooker_remaining_minutes`, `miocooker_keep_warm_minutes` | Minutes left to cook; minutes the dish has been kept warm. |
| `miocooker_program_info` | The label `program`: the id of the program, while the cooker shows one. |
| `miocooker_programs_started_total` | Starts through the gateway: `program` and `source` — `page`, `mqtt` or `alice`. |
| `miocooker_program_ends_total` | Ends of cooking by program: `completed` (to its end or into keep-warm) and `cancelled`. |
| `miocooker_cooking_seconds_total` | How many seconds each program cooked. |
| `miocooker_recipe_steps_started_total` | The steps of the recipes in steps that the gateway started itself: `recipe` and the number `step`. |
| `miocooker_alice_device_online` | 1 when the adapter last found the cooker online for Yandex. |
| `miocooker_alice_actions_total` | Commands from Yandex: `action` (`on`, `off`, `program`, `temperature`, `duration`, `recipe`) and `result` — `done` or the error code Yandex got. |
| `miocooker_alice_queries_total` | Asks for the cooker's state from Yandex, and how each was answered. |
| `miocooker_alice_discoveries_total`, `miocooker_alice_notifications_total` | Lists of devices asked for and changes reported: `kind` (`state`, `discovery`) and `result` (`accepted`, `deferred`, `suspended`). |
| `miocooker_alice_selected_program_info` | The programme chosen by voice and waiting to be started, while the choice lasts. |
| `miocooker_alice_uncertain_command` | 1 after a start the gateway did not confirm: while it stands, Yandex cannot start the cooker. |
| `miocooker_alice_allow_start` | The value of the `allow_start` setting. |

**The services themselves**

| Metric | What it tells |
| --- | --- |
| `miocooker_polls_total`, `miocooker_poll_duration_seconds` | Asks of the cooker's state: `ok` or the kind of error, and how long they took. |
| `miocooker_miio_retries_total`, `miocooker_info_requests_total` | Requests to the cooker sent again, and the asks for its model and versions. |
| `miocooker_last_poll_timestamp_seconds` | When the cooker last answered. |
| `miocooker_commands_total`, `miocooker_command_duration_seconds`, `miocooker_commands_dropped_total`, `miocooker_command_queue` | Commands: action, source and result; how long they took; which were lost in the MQTT queue, and how many wait. |
| `miocooker_mqtt_connected`, `miocooker_mqtt_disconnections_total`, `miocooker_mqtt_publications_total` | The broker connection: its state, the drops, and the messages by topic (`ok` or `failed`). |
| `miocooker_http_requests_total`, `miocooker_http_request_duration_seconds` | Requests of the page and its API: `method`, `route` (the path as the code names it, or `other`) and `status`. |
| `miocooker_alice_gateway_requests_total`, `miocooker_alice_gateway_request_duration_seconds`, `miocooker_alice_gateway_last_success_timestamp_seconds` | The adapter's calls to the gateway's API: `/api/state` or `/api/command`, the result, and when the gateway last answered. |
| `miocooker_alice_linked` | 1 while the Yandex account is linked. |
| `miocooker_alice_http_requests_total`, `miocooker_alice_http_request_duration_seconds` | Requests to the adapter: `method`, `route` and `status`. |
| `miocooker_alice_oauth_tokens_total`, `miocooker_alice_logins_total` | Asks for tokens (`grant`, `issued` or the refusal) and the owner's sign-ins on the linking page. |
| `miocooker_alice_notifications_pending`, `miocooker_alice_callback_blocked`, `miocooker_alice_journal_rows` | Reports waiting for Yandex to take them; 1 when Yandex refused them for good; the rows of the adapter's command journal. |
| `miocooker_build_info`, `process_start_time_seconds`, `process_resident_memory_bytes` | The versions (`component` is `gateway` or `alice`), when the process started and its memory. |

**Labels of the image and service discovery.** The image carries the `org.opencontainers.image.*` labels (title, description, source, license) and `prometheus.io/scrape="true"`, `prometheus.io/path="/metrics"`, `prometheus.io/scheme="http"`, `prometheus.io/port`, which Docker container discovery looks for (`docker_sd_configs` of Prometheus and vmagent). The two services serve `/metrics` on different ports, so the page's port is written in the `Dockerfile` and the `alice` service in `docker-compose.yml` is labelled with its own. With another `web.port` than the default, change the port in the `miocooker` service's `ports` and the label with it.

The containers run in the project's Docker network, and their ports are published on every address of the machine. Discovery sees the container's address inside that network, which changes whenever the container is recreated and cannot be reached from another machine, so the job takes the machine's own address, written into the job, and the port from the label. A port published on every address comes twice to discovery (IPv4 and IPv6); the IPv4 one is taken. The job sends the adapter's token with every request; the gateway ignores that header:

```yaml
scrape_configs:
  - job_name: miocooker
    authorization:
      type: Bearer
      credentials: "<the token from MIOCOOKER_ALICE_METRICS_TOKEN>"
    docker_sd_configs:
      - host: unix:///var/run/docker.sock
        match_first_network: false
        filters:
          - name: label
            values: ["prometheus.io/scrape=true"]
    relabel_configs:
      - action: keep  # a port published on every address of the machine; IPv4, its IPv6 twin is not needed
        source_labels: [__meta_docker_port_public_ip]
        regex: 0\.0\.0\.0
      - source_labels: [__meta_docker_container_label_prometheus_io_port]
        regex: ([0-9]+)
        target_label: __address__
        replacement: "192.168.203.10:$1"  # this machine
      - source_labels: [__meta_docker_container_label_prometheus_io_path]
        regex: (/.+)
        target_label: __metrics_path__
      - source_labels: [__meta_docker_container_label_com_docker_compose_service]
        regex: (.+)
        target_label: service
```

A ready Grafana dashboard is [deploy/grafana-dashboard.json](deploy/grafana-dashboard.json): what the cooker does now, the cooking of the period, polls and commands, Yandex's requests, the memory of the services. In Grafana: Dashboards → New → Import, upload the file. The datasource of the file is named by the id it has on the author's server: choose your own after the import.

## Configuration

Environment variables override the TOML file and are read from `local/endpoints.env`. Recreate the container after editing them.

| Variable | Purpose |
| --- | --- |
| `MIOCOOKER_COOKER_IP`, `MIOCOOKER_COOKER_TOKEN` | Cooker address and token instead of `[cooker]`. |
| `MIOCOOKER_MQTT_HOST`, `MIOCOOKER_MQTT_PORT`, `MIOCOOKER_MQTT_TLS` | Broker address, port and TLS (`true` or `false`). |
| `MIOCOOKER_MQTT_USERNAME`, `MIOCOOKER_MQTT_PASSWORD` | Broker authentication. |
| `MIOCOOKER_WEB_HOST` | Address of the page instead of `[web] host`: `docker-compose.yml` sets it, so that the container listens on all of its own addresses even when the configuration names an address of the machine. |

The TOML settings are described in [config.example.toml](config.example.toml): `name`, `language` (`ru` or `en`), poll intervals, `allow_raw`, `settings_file`, `[xiaomi]`, `[cooker]` (`sensor_slope` and `sensor_intercept` for sous-vide among its settings, and `bowl_litres`, the volume of the bowl the recipes count for), `[mqtt]`, `[web]`.

`[xiaomi]` names the two files the sign-in writes, whether it is `miocooker login` or the setup page: `credentials` (the account sign-in, `login.json`) and `devices` (the cookers with their tokens, `devices.json`). Relative names count from the configuration file. A `[cooker]` section without `ip` and `token` takes the cooker from `devices.json`; with several cookers choose one with `did`. The cloud region is read from the redirect that follows the sign-in; there is nothing to configure.

`settings_file` is the file the gateway saves the [auto keep warm](#auto-keep-warm) setting to, the one switched on the page: `settings.json`, with the same rule for relative names. It holds no tokens.

`allow_raw = true` unlocks two things: starting an arbitrary hex profile and any miIO command through `{"action":"raw","method":…,"params":[…]}`. An invalid profile or command can change the cooker's settings, so both stay closed by default.

## Limitations

- The cooker and the gateway must share an L2 segment: miIO uses UDP port 54321. The gateway and the adapter reach the cooker's address from an ordinary Docker network, but the search for devices is a broadcast on the network, which does not leave a container's network. So the one-off `tools` service runs in the host's own network: `docker compose run --rm tools discover` lists the devices on the network, and `docker compose run --rm tools login` finds the cooker even when the cloud names a stale address. The sign-in from the page checks the cooker at the cloud's address only; when that fails, sign in with that command.
- After the sign-in the model and MAC come from `devices.json`. With a token set by hand the gateway takes the MAC from the cooker's reply or from the host's ARP table, which exists only outside Docker. When the cooker is offline at startup the gateway exits with an error and is restarted; in a container without `mac` the Home Assistant device is named by the address. So setting the MAC is the safer choice.
- `local/login.json` and `local/devices.json` hold the tokens of the account and of the cookers. The `local/` directory is excluded from Git; do not copy these files anywhere others can read them.
- The QR sign-in is the only step that needs the internet and the Xiaomi cloud. A repeated sign-in, from the command line or from the page, reuses the saved `login.json` while Xiaomi accepts it and shows a QR code again otherwise.
- Commands on `cooker/command` run without confirmation. Allow publishing to that topic only to trusted clients through the broker's ACL.
- The web page has no password and no encryption, and under Compose its port is published on every address of the machine: anyone who reaches the port can start a program, and while no cooker is configured can sign the gateway in to their own Xiaomi account from the page. Keep the port inside the home network. Without Compose the page listens on every address by default too; `host = "127.0.0.1"` in `[web]` keeps it on this machine.
- The gateway starts again once the page has found the cooker, so it needs a restart policy: `restart: unless-stopped` in Compose (already in `docker-compose.yml`) or `Restart=always` in a systemd unit.
- A busy cooker often does not answer `miio.info`. The gateway copes: the model comes from the configuration, the MAC from the configuration, the cooker's reply or the host's ARP table, and `miio.info` is retried every 10 minutes until it succeeds.
- The temperature is the reading of the bottom sensor as the cooker reports it with its state. Yoghurt and sous-vide record none of it into the history, so `temp-history` is empty during a sous-vide: read `temperature` in the state instead.
- Custom temperature curves are not supported; a profile taken from the app can be sent as `profile_hex`, [sous-vide](#sous-vide) keeps a constant temperature, a start can be [put off](#delayed-start), and keep-warm after a program can be [left on or taken off](#auto-keep-warm). The duration of a factory program is changed the way Mi Home changes it: two time bytes in the header are rewritten and the checksum is computed again. For sous-vide this is verified on the device (three minutes, stopped by itself); for factory programs it is not: start a program with another duration and compare the time on the display. The choice of keep-warm after a program is verified on `chunmi.cooker.normal2`, not on other models. The checksum is now always computed again before sending: two factory profiles (`refan`, `sweet_rice`) carry a wrong one in the source data.
- The gateway cannot tell whether the lid is open or whether there is food inside. Starting a program heats the appliance.

## Development

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m pytest
```

When python-miio is installed, `tests/test_protocol.py` compares request frames with it byte for byte. The tests run a local emulation of the Xiaomi services ([tests/fake_xiaomi.py](tests/fake_xiaomi.py)) and never leave the loopback interface. [GPL-3.0 license](LICENSE) · [Protocol and profile sources](NOTICE)
