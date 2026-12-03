"use strict";

// The page of the cooker: what it is doing, read off a coil dial, and its programs.
(() => {
  const SVG = "http://www.w3.org/2000/svg";
  // Word forms after a number: Russian picks one of three, English one of two.
  const russian = (one, few, many) => (number) => {
    const tail = number % 10, hundred = number % 100;
    return tail === 1 && hundred !== 11 ? one : tail >= 2 && tail <= 4 && (hundred < 12 || hundred > 14) ? few : many;
  };
  const english = (one, many) => (number) => (number === 1 ? one : many);
  const TEXT = {
    ru: {
      left: "до готовности", startIn: "до старта", keeping: "на подогреве", bottom: "температура дна",
      noData: "Нет данных", away: "Не отвечает", online: "На связи", connecting: "Подключение…",
      noBridge: "Шлюз не отвечает", control: "Управление", program: "Программа", duration: "Длительность",
      choose: "Выберите программу", unit: "мин", start: "Запустить", stop: "Остановить",
      since: "с", degrees: "°C",
      minutes: russian("минута", "минуты", "минут"), hours: russian("час", "часа", "часов"),
      started: (name, length) => `Запущено: ${name}${length ? ` (${length})` : ""}.`,
      stopped: "Остановлено.",
      failure: (reason) => `Не получилось: ${reason}.`,
      failed: {
        invalid_command: "неверная команда", unreachable: "мультиварка не отвечает",
        timeout: "шлюз не ответил за минуту", rejected: "шлюз отклонил запрос",
        network: "шлюз не отвечает", duration: "длительность вне пределов программы",
      },
      whileCooking: "Чтобы запустить другую программу, сначала остановите эту.",
      whileAway: "Проверьте, что мультиварка включена и подключена к сети.",
    },
    en: {
      left: "left to cook", startIn: "until start", keeping: "keeping warm", bottom: "bottom temperature",
      noData: "No data yet", away: "Not answering", online: "Connected", connecting: "Connecting…",
      noBridge: "Gateway not answering", control: "Controls", program: "Program", duration: "Duration",
      choose: "Choose a program", unit: "min", start: "Start", stop: "Stop",
      since: "since", degrees: "°C",
      minutes: english("minute", "minutes"), hours: english("hour", "hours"),
      started: (name, length) => `Started: ${name}${length ? ` (${length})` : ""}.`,
      stopped: "Stopped.",
      failure: (reason) => `It did not work: ${reason}.`,
      failed: {
        invalid_command: "invalid command", unreachable: "the cooker is not answering",
        timeout: "the gateway did not answer within a minute", rejected: "the gateway rejected the request",
        network: "the gateway is not answering", duration: "a duration the program does not allow",
      },
      whileCooking: "Stop the running program before starting another one.",
      whileAway: "Check that the cooker is plugged in and connected to the network.",
    },
  };
  const POLL_SECONDS = 3;

  const byId = (id) => document.getElementById(id);
  const RING = 2 * Math.PI * 190;  // the length of the ring around the coil
  const dial = byId("dial"), value = byId("value"), mode = byId("mode"), hint = byId("hint");
  const progress = byId("progress");
  const facts = byId("facts"), stop = byId("stop"), start = byId("start"), message = byId("message"), link = byId("link");
  const select = byId("program"), description = byId("description"), programLabel = byId("program-label");
  const fixed = byId("duration-fixed"), amount = byId("amount"), minutes = byId("minutes"), range = byId("duration-range");
  const blocked = byId("blocked");

  let view = { language: "ru", programs: [], state: null, reachable: null };
  let t = TEXT.ru, built = null, lost = false, busy = false, chosen = "", filledFor = null, shown = "", shownMode = "";

  const set = (element, text) => {
    if (element.textContent !== text) element.textContent = text;
  };
  const clock = (minutes) => `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;
  const length = (total) => {
    // 40 минут, 1 час 30 минут, 24 часа
    const hours = Math.floor(total / 60), rest = total % 60;
    const parts = [];
    if (hours) parts.push(`${hours} ${t.hours(hours)}`);
    if (rest || !hours) parts.push(`${rest} ${t.minutes(rest)}`);
    return parts.join(" ");
  };

  function buildCoil() {
    // An induction coil seen from above: a winding from the centre outwards.
    const path = document.createElementNS(SVG, "path");
    const turns = 3.5, inner = 116, outer = 174, steps = 560, sweep = turns * 2 * Math.PI;
    let d = "";
    for (let i = 0; i <= steps; i++) {
      const angle = -Math.PI / 2 + sweep * i / steps;
      const radius = inner + (outer - inner) * i / steps;
      d += `${i ? " L" : "M"}${(200 + radius * Math.cos(angle)).toFixed(1)} ${(200 + radius * Math.sin(angle)).toFixed(1)}`;
    }
    path.setAttribute("d", d);
    byId("winding").append(path);
    path.style.setProperty("--length", path.getTotalLength().toFixed(0));
    dial.classList.add("is-drawn");
  }

  function reading(state) {
    if (state.mode === "precook") return { text: clock(state.delay ?? state.remaining ?? 0), hint: t.startIn, heat: "warm" };
    if (state.cooking) return { text: clock(state.remaining ?? 0), hint: t.left, heat: "heat" };
    if (state.keep_warm) return { text: clock(state.keep_warm_minutes ?? 0), hint: t.keeping, heat: "warm" };
    if (Number.isInteger(state.temperature)) return { text: `${state.temperature}°`, hint: t.bottom, heat: "idle" };
    return { text: "", hint: "", heat: "idle" };
  }

  function showValue(text) {
    if (text === shown) return;
    shown = text;
    value.replaceChildren(...[...text].map((character) => {
      const cell = document.createElement("span");
      cell.className = character === ":" ? "colon" : character === "°" ? "unit" : /\d/.test(character) ? "digit" : "dash";
      cell.textContent = character;
      return cell;
    }));
    value.setAttribute("aria-label", text);
    if (shownMode !== mode.textContent) {
      // The dial settles afresh when the cooker changes what it is doing.
      shownMode = mode.textContent;
      value.classList.remove("settle");
      void value.offsetWidth;
      value.classList.add("settle");
    }
  }

  function buildPrograms() {
    select.replaceChildren(
      new Option(t.choose, ""), ...view.programs.map((program) => new Option(program.name, program.id)));
    set(byId("control-title"), t.control);
    set(programLabel, t.program);
    set(byId("duration-label"), t.duration);
    set(byId("unit"), t.unit);
    set(start, t.start);
    set(stop, t.stop);
    document.documentElement.lang = view.language;
    built = view.language;
  }

  function render() {
    const state = view.state;
    const away = view.reachable === false || lost;
    const cooking = !!(state && state.cooking);
    const current = away ? { text: "", hint: "", heat: "away" } : state ? reading(state) : { text: "", hint: "", heat: "pending" };
    dial.dataset.heat = current.heat;
    set(mode, lost ? t.noBridge : away ? t.away : state ? state.mode_label : t.noData);
    // The ring fills as the program proceeds and is whole while keeping warm.
    let done = 0;
    if (state && state.keep_warm) done = 1;
    else if (state && cooking && state.mode !== "precook" && state.duration > 0) {
      done = Math.min(Math.max((state.duration - (state.remaining ?? 0)) / state.duration, 0), 1);
    }
    progress.style.strokeDashoffset = (done <= 0 ? RING + 6 : RING * (1 - done)).toFixed(1);
    showValue(away || !state || !current.text ? "—" : current.text);
    set(hint, away || !state ? "" : current.hint);

    const details = [];
    if (!away && state) {
      const busyCooker = cooking || state.keep_warm;
      if (busyCooker && state.program_label) details.push(state.program_label);
      if (cooking && state.stage_label) details.push(state.stage_label);
      if (busyCooker && Number.isInteger(state.temperature)) details.push(`${state.temperature} ${t.degrees}`);
      if (busyCooker && state.start_time) details.push(`${t.since} ${state.start_time}`);
    }
    set(facts, details.join(", "));

    // While the cooker is busy the list shows its program, otherwise what was chosen.
    if (cooking && state.program) select.value = state.program;
    else if (chosen && view.programs.some((program) => program.id === chosen)) select.value = chosen;
    if (!view.programs.some((program) => program.id === select.value)) select.value = "";
    const program = view.programs.find((item) => item.id === select.value) || null;
    select.disabled = busy || away || !state || cooking;
    set(description, program ? program.description : "");

    // The duration the cooker reports while it cooks; otherwise the program's own, open to change where the program allows.
    const reported = cooking && Number.isInteger(state.duration) ? state.duration : null;
    const editable = !reported && !!program && program.minutes_min !== program.minutes_max;
    fixed.hidden = editable;
    amount.hidden = !editable;
    range.hidden = !editable;
    if (editable) {
      if (filledFor !== program.id) {  // another program: its own duration
        minutes.value = program.minutes;
        filledFor = program.id;
      }
      minutes.min = program.minutes_min;
      minutes.max = program.minutes_max;
      minutes.step = [15, 5].find((step) => (program.minutes - program.minutes_min) % step === 0
        && (program.minutes_max - program.minutes_min) % step === 0) || 1;
      minutes.disabled = busy || away || !state;
      set(range, program.duration_range);
    } else {
      filledFor = null;
    }
    set(fixed, reported !== null ? length(reported) : program ? program.duration : "—");

    stop.hidden = !(!away && state && (cooking || state.keep_warm));
    stop.disabled = busy;
    start.disabled = busy || away || !state || cooking || !program;
    const note = lost ? "" : cooking ? t.whileCooking : away ? t.whileAway : "";
    set(blocked, note);
    blocked.hidden = !note;
  }

  async function send(command, done) {
    busy = true;
    set(message, "");
    render();
    let note = done;
    try {
      const response = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(command),
      });
      const body = await response.json().catch(() => null);
      if (response.ok && body && body.status === "ok") {
        if (body.state) {
          view.state = body.state;
          view.reachable = true;
        }
      } else {
        // The gateway names what went wrong; a rejected request or a lost connection is named here.
        const status = body ? body.status : "";
        note = t.failure((body && body.error) || t.failed[status] || t.failed[response.status === 403 ? "rejected" : "network"]);
      }
    } catch (error) {
      note = t.failure(t.failed.network);
    }
    busy = false;
    set(message, note);
    render();
  }

  select.addEventListener("change", () => {
    chosen = select.value;
    render();
  });
  start.addEventListener("click", () => {
    const program = view.programs.find((item) => item.id === select.value);
    if (!program || start.disabled) return;
    const open = program.minutes_min !== program.minutes_max;
    const wanted = Number(minutes.value);
    if (open && !(minutes.value.trim() && minutes.checkValidity())) {
      set(message, t.failure(t.failed.duration));
      return;
    }
    send(
      { action: "start", profile: program.id, ...(open ? { minutes: wanted } : {}) },
      t.started(program.name, open && wanted !== program.minutes ? length(wanted) : ""),
    );
  });
  stop.addEventListener("click", () => send({ action: "stop" }, t.stopped));

  async function poll() {
    try {
      const response = await fetch("/api/state", { cache: "no-store", headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(String(response.status));
      view = await response.json();
      lost = false;
      t = TEXT[view.language] || TEXT.ru;
      if (built !== view.language) buildPrograms();
      set(byId("name"), view.name);
      document.title = view.name;
    } catch (error) {
      lost = true;
    }
    set(link, lost ? t.noBridge : view.reachable === false ? t.away : view.state ? t.online : t.connecting);
    render();
    setTimeout(poll, POLL_SECONDS * 1000);
  }

  progress.style.strokeDasharray = RING.toFixed(1);
  buildCoil();
  poll();
})();
