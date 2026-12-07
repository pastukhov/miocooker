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
      left: "до готовности", startIn: "до старта", keeping: "на подогреве",
      noData: "Нет данных", away: "Не отвечает", online: "На связи", connecting: "Подключение…",
      noBridge: "Шлюз не отвечает", control: "Управление", program: "Программа", duration: "Длительность",
      temperature: "Температура",
      choose: "Выберите программу", unit: "мин", start: "Запустить", stop: "Остановить",
      since: "с", degrees: "°C", target: "цель",
      recipe: "Рецепт", ingredients: "Ингредиенты", steps: "Приготовление",
      untested: "Рецепты написаны под программы и ещё не проверены в этой мультиварке.",
      delay: "Начать через", ready: (time, tomorrow) => tomorrow ? `готово завтра к ${time}` : `готово к ${time}`,
      later: (length) => `старт через ${length}`,
      day: "вместе с программой дольше суток: уменьшите задержку",
      // Short enough for the field on the desktop layout, where the list is as wide as the dial.
      warmth: "После готовки", warmOn: "с подогревом", warmOff: "без подогрева",
      warmthSaved: (on) => on ? "После готовки мультиварка будет поддерживать тепло." : "После готовки мультиварка не будет поддерживать тепло.",
      minutes: russian("минута", "минуты", "минут"), hours: russian("час", "часа", "часов"),
      started: (name, length) => `Запущено: ${name}${length ? ` (${length})` : ""}.`,
      stopped: "Остановлено.",
      step: (step, of) => `ступень ${step} из ${of}`,
      failure: (reason) => `Не получилось: ${reason}.`,
      failed: {
        invalid_command: "неверная команда", unreachable: "мультиварка не отвечает",
        timeout: "шлюз не ответил за минуту", rejected: "шлюз отклонил запрос",
        network: "шлюз не отвечает", duration: "длительность вне пределов программы",
        temperature: "температура вне пределов", delay: "отложенный старт не меньше минуты",
        day: "задержка и программа вместе дольше суток", setup: "сначала войдите в аккаунт Xiaomi",
      },
      whileCooking: "Чтобы запустить другую программу, сначала остановите эту.",
      whileAway: "Проверьте, что мультиварка включена и подключена к сети.",
      setup: "Настройка", setupTitle: "Вход в Xiaomi Home", setupCode: "QR-код для входа",
      asking: "Запрашиваю код…", scan: "Отсканируйте код в приложении Xiaomi Home на телефоне. Код обновляется сам.",
      checking: "Вход выполнен. Ищу мультиварку в сети…",
      saved: (name) => `Мультиварка «${name}» найдена. Шлюз перезапускается…`,
      expired: "Код не был отсканирован за пять минут.", again: "Показать код ещё раз",
      silent: (names) => `${names}: не отозвалась в сети. Включите мультиварку и повторите.`,
      none: "В этом аккаунте нет мультиварки, которую шлюз умеет обслуживать.",
      several: (list) => `Найдено несколько мультиварок: ${list}. Укажите одну в config.toml (cooker.did) и перезапустите шлюз.`,
      retry: "Повторить",
    },
    en: {
      left: "left to cook", startIn: "until start", keeping: "keeping warm",
      noData: "No data yet", away: "Not answering", online: "Connected", connecting: "Connecting…",
      noBridge: "Gateway not answering", control: "Controls", program: "Program", duration: "Duration",
      temperature: "Temperature",
      choose: "Choose a program", unit: "min", start: "Start", stop: "Stop",
      since: "since", degrees: "°C", target: "target",
      recipe: "Recipe", ingredients: "Ingredients", steps: "Method",
      untested: "The recipes are written for the programs and have not been tried on the cooker yet.",
      delay: "Start in", ready: (time, tomorrow) => tomorrow ? `ready tomorrow at ${time}` : `ready at ${time}`,
      later: (length) => `starts in ${length}`,
      day: "longer than a day with the program: a shorter delay",
      warmth: "After cooking", warmOn: "keep warm", warmOff: "do not keep warm",
      warmthSaved: (on) => on ? "After cooking the cooker will keep the dish warm." : "After cooking the cooker will not keep the dish warm.",
      minutes: english("minute", "minutes"), hours: english("hour", "hours"),
      started: (name, length) => `Started: ${name}${length ? ` (${length})` : ""}.`,
      stopped: "Stopped.",
      step: (step, of) => `step ${step} of ${of}`,
      failure: (reason) => `It did not work: ${reason}.`,
      failed: {
        invalid_command: "invalid command", unreachable: "the cooker is not answering",
        timeout: "the gateway did not answer within a minute", rejected: "the gateway rejected the request",
        network: "the gateway is not answering", duration: "a duration the program does not allow",
        temperature: "a temperature the cooker does not hold", delay: "a later start of at least one minute",
        day: "the delay and the program together are longer than a day", setup: "sign in to Xiaomi Home first",
      },
      whileCooking: "Stop the running program before starting another one.",
      whileAway: "Check that the cooker is plugged in and connected to the network.",
      setup: "Setup", setupTitle: "Sign in to Xiaomi Home", setupCode: "QR code to sign in",
      asking: "Asking for a code…", scan: "Scan the code with the Xiaomi Home app on your phone. It is replaced by itself.",
      checking: "Signed in. Looking for the cooker on the network…",
      saved: (name) => `Cooker «${name}» found. The gateway is restarting…`,
      expired: "The code was not scanned within five minutes.", again: "Show the code again",
      silent: (names) => `${names}: no answer on the network. Turn the cooker on and try again.`,
      none: "This account has no cooker the gateway can serve.",
      several: (list) => `Several cookers were found: ${list}. Name one in config.toml (cooker.did) and restart the gateway.`,
      retry: "Try again",
    },
  };
  const POLL_SECONDS = 3;
  const MINUTES_A_DAY = 24 * 60;  // the cooker takes a time of day as the next one: a dish may be ready tomorrow

  const byId = (id) => document.getElementById(id);
  const RING = 2 * Math.PI * 190;  // the length of the ring around the coil
  const dial = byId("dial"), value = byId("value"), mode = byId("mode"), hint = byId("hint");
  const progress = byId("progress");
  const facts = byId("facts"), stop = byId("stop"), start = byId("start"), message = byId("message"), link = byId("link");
  const select = byId("program"), description = byId("description"), programLabel = byId("program-label");
  const fixed = byId("duration-fixed"), amount = byId("amount"), minutes = byId("minutes"), range = byId("duration-range");
  const heatField = byId("temperature-field"), heatFixed = byId("temperature-fixed"), heatAmount = byId("temperature-amount");
  const heat = byId("temperature");
  const delayField = byId("delay-field"), delay = byId("delay"), delayNote = byId("delay-note");
  const warmthField = byId("warmth-field"), warmth = byId("warmth");
  const controlTitle = byId("control-title"), fields = byId("fields");
  const setupBlock = byId("setup"), setupCode = byId("setup-code"), setupStatus = byId("setup-status");
  const setupRetry = byId("setup-retry");
  const blocked = byId("blocked");
  const recipeBlock = byId("recipe");

  let view = { language: "ru", programs: [], state: null, reachable: null, hold_running: null, auto_keep_warm: null };
  let t = TEXT.ru, built = null, lost = false, busy = false, chosen = "", filledFor = null, laterFor = null;
  let shown = "", shownMode = "", warmthPending = null;
  // The dish of every program in amounts for the bowl: asked for once per language of the page.
  let book = null, booked = null, shownRecipe = "";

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
    // The idle temperature is the bottom's; the dial shows the number alone, the facts line names it.
    if (Number.isInteger(state.temperature)) return { text: `${state.temperature}°`, hint: "", heat: "idle" };
    return { text: "", hint: "", heat: "idle" };
  }

  const sinceMidnight = () => Math.ceil((Date.now() - new Date().setHours(0, 0, 0, 0)) / 60000);

  // The minute since midnight when the dish would be ready with the delay typed and a program of
  // `duration` minutes: from MINUTES_A_DAY on it is tomorrow. Null without a delay, NaN when the
  // field holds no number.
  function readyMinute(duration) {
    const later = delayField.hidden ? "" : delay.value.trim();
    if (!later) return null;
    if (!delay.checkValidity()) return NaN;
    return sinceMidnight() + Number(later) + duration;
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
      // By name, in the page's language: the recipes would otherwise come in the groups they are built in.
    new Option(t.choose, ""), ...[...view.programs]
      .sort((one, other) => one.name.localeCompare(other.name, view.language || undefined))
      .map((program) => new Option(program.name, program.id)));
    set(byId("control-title"), t.control);
    set(programLabel, t.program);
    set(byId("duration-label"), t.duration);
    set(byId("temperature-label"), t.temperature);
    set(byId("unit"), t.unit);
    set(byId("delay-label"), t.delay);
    set(byId("delay-unit"), t.unit);
    set(byId("warmth-label"), t.warmth);
    warmth.replaceChildren(new Option(t.warmOn, "on"), new Option(t.warmOff, "off"));
    set(start, t.start);
    set(stop, t.stop);
    document.documentElement.lang = view.language;
    built = view.language;
  }

  // The sign-in shown while no cooker is configured: a QR code until it is scanned, then what
  // became of the search. It stays as it last was while the gateway restarts with the cooker found.
  function renderSetup(setup) {
    document.documentElement.lang = view.language;
    set(controlTitle, t.setup);  // as the heading says; the sign-in itself is named under it
    if (setupCode.alt !== t.setupCode) setupCode.alt = t.setupCode;
    const offered = setup.code > 0;
    setupCode.hidden = !offered;
    if (offered) {
      // Each new code is another image; the number spares reloading the one on show.
      if (setupCode.dataset.code !== String(setup.code)) {
        setupCode.dataset.code = String(setup.code);
        setupCode.src = `/api/setup/code?v=${setup.code}`;
      }
    } else {
      delete setupCode.dataset.code;
    }
    const named = (cooker) => cooker.name || cooker.model || "";
    const silent = setup.cookers.filter((cooker) => cooker.supported && !cooker.found).map(named);
    const found = setup.cookers.filter((cooker) => cooker.found);
    let status, again = false, retry = false;
    switch (setup.phase) {
      case "waiting": status = offered ? t.scan : t.asking; break;
      case "checking": status = t.checking; break;
      case "saved": status = t.saved(found.map(named).join(", ")); break;
      case "expired": status = t.expired; again = true; break;
      case "off-line":
        // Supported cookers that kept silent can be switched on and looked for again.
        status = silent.length ? t.silent(silent.join(", ")) : t.none;
        retry = silent.length > 0;
        break;
      case "several":
        status = t.several(found.map((cooker) => `${named(cooker)} (did ${cooker.did})`).join(", "));
        break;
      default: status = t.failure(setup.error); retry = true;
    }
    set(setupStatus, status);
    // The row with the button goes with it, so that no gap is left under the status.
    setupRetry.parentElement.hidden = !(again || retry);
    set(setupRetry, again ? t.again : t.retry);
  }

  function render() {
    const state = view.state;
    const away = view.reachable === false || lost;
    const setup = view.setup || null;
    const cooking = !!(state && state.cooking);
    const current = away ? { text: "", hint: "", heat: "away" }
      : setup ? { text: "—", hint: "", heat: "idle" }
      : state ? reading(state) : { text: "", hint: "", heat: "pending" };
    dial.dataset.heat = current.heat;
    set(mode, lost ? t.noBridge : away ? t.away : setup ? t.setup : state ? state.mode_label : t.noData);
    // The ring fills as the program proceeds and is whole while keeping warm.
    let done = 0;
    if (state && state.keep_warm) done = 1;
    else if (state && cooking && state.mode !== "precook" && state.duration > 0) {
      done = Math.min(Math.max((state.duration - (state.remaining ?? 0)) / state.duration, 0), 1);
    }
    progress.style.strokeDashoffset = (done <= 0 ? RING + 6 : RING * (1 - done)).toFixed(1);
    showValue(away || !state || !current.text ? "—" : current.text);
    set(hint, away || !state ? "" : current.hint);

    // While no cooker is configured the column carries the sign-in instead of the controls.
    setupBlock.hidden = !setup;
    fields.hidden = !!setup;
    if (setup) {
      set(facts, "");
      blocked.hidden = true;
      stop.hidden = true;
      start.hidden = true;
      recipeBlock.hidden = true;
      set(message, "");
      if (!lost) renderSetup(setup);
      return;
    }
    start.hidden = false;
    set(controlTitle, t.control);

    const holding = cooking && !!view.hold_running;
    // A hold or a recipe that is one: shown by its own name, not by the yoghurt program the cooker reports.
    const running = cooking ? view.programs.find((item) => item.id === state?.program && item.temperature_min !== undefined) : null;
    const details = [];
    if (!away && state) {
      const busyCooker = cooking || state.keep_warm;
      if (busyCooker && state.program_label) details.push(running ? running.name : state.program_label);
      // A hold has no stages of its own; the one the cooker reports belongs to its yoghurt program.
      // A wait for a scheduled start has none either: the cooker repeats its first stage then.
      if (cooking && state.mode !== "precook" && state.stage_label && !holding) details.push(state.stage_label);
      // In a hold the bottom sensor reads below the water it keeps: the target is named, the reading follows as it is.
      if (holding && Number.isInteger(view.hold_running.temperature)) details.push(`${t.target} ${view.hold_running.temperature} ${t.degrees}`);
      if (busyCooker && Number.isInteger(state.temperature)) details.push(`${state.temperature} ${t.degrees}`);
      if (state.mode === "precook" && state.ready_time) {
        // The ready time the cooker was given, written as the dial writes times; a dish ready
        // after midnight is tomorrow's, counted as for the note under the delay.
        const [hour, minute] = state.ready_time.split(":").map(Number);
        if (Number.isInteger(hour) && Number.isInteger(minute)) {
          const tomorrow = sinceMidnight() + (state.delay ?? 0) + (state.duration ?? 0) >= MINUTES_A_DAY;
          details.push(t.ready(clock(hour * 60 + minute), tomorrow));
        }
      }
      // A recipe in steps names the step the cooker is on.
      if (busyCooker && Array.isArray(state.step)) details.push(t.step(state.step[0], state.step[1]));
      if (busyCooker && state.start_time) details.push(`${t.since} ${state.start_time}`);
    }
    set(facts, details.join(", "));

    // While the cooker is busy the list shows its program, otherwise what was chosen.
    // A plain hold shows as the yoghurt program: the list names it "hold"; a recipe has its own entry.
    if (cooking) select.value = view.programs.some((item) => item.id === state.program) ? state.program : holding ? "hold" : state.program;
    else if (chosen && view.programs.some((program) => program.id === chosen)) select.value = chosen;
    if (!view.programs.some((program) => program.id === select.value)) select.value = "";
    const program = view.programs.find((item) => item.id === select.value) || null;
    const isHold = !!program && program.temperature_min !== undefined;  // the hold and the recipes that are one
    // The multicooker takes a temperature of its own; the other recipes keep theirs.
    const manual = isHold && program.temperature_min < program.temperature_max;
    select.disabled = busy || away || !state || cooking;
    set(description, program ? program.description : "");

    // The water temperature of a hold: the one the cooker keeps while it holds, otherwise one to choose.
    const heatReported = holding ? view.hold_running.temperature : null;
    heatField.hidden = !isHold;
    heatFixed.hidden = !isHold || (manual && heatReported === null);
    heatAmount.hidden = !isHold || !manual || heatReported !== null;
    if (isHold) {
      if (heatReported !== null || !manual) {
        set(heatFixed, `${heatReported ?? program.temperature_min} ${t.degrees}`);
      } else {
        heat.min = program.temperature_min;
        heat.max = program.temperature_max;
        heat.disabled = busy || away || !state;
      }
    }

    // The duration the cooker reports while it cooks; otherwise the program's own, open to change where the program allows.
    const reported = cooking && Number.isInteger(state.duration) ? state.duration : null;
    const editable = !reported && !!program && program.minutes_min !== program.minutes_max;
    fixed.hidden = editable;
    amount.hidden = !editable;
    range.hidden = !editable || !program.duration_range;
    if (editable) {
      if (filledFor !== program.id) {  // another program: its own values
        minutes.value = program.minutes;
        if (isHold) heat.value = program.temperature ?? 60;
        filledFor = program.id;
      }
      minutes.min = program.minutes_min;
      minutes.max = program.minutes_max;
      minutes.step = [15, 5].find((step) => (program.minutes - program.minutes_min) % step === 0
        && (program.minutes_max - program.minutes_min) % step === 0) || 1;
      minutes.disabled = busy || away || !state;
      set(range, program.duration_range || "");
    } else {
      filledFor = null;
    }
    set(fixed, reported !== null ? length(reported) : program ? program.duration : "—");

    // A later start, for the programs the cooker schedules; an empty field means now.
    const schedulable = !!program && !!program.schedule && !cooking;
    delayField.hidden = !schedulable;
    if (schedulable) {
      if (laterFor !== program.id) {  // another program: no delay is carried over
        delay.value = "";
        laterFor = program.id;
      }
      delay.disabled = busy || away || !state;
      // The gateway computes the same minute and refuses a delay that does not fit in a day with the program.
      const duration = editable ? Number(minutes.value) : program.minutes;
      const ready = readyMinute(duration);
      const note = !Number.isInteger(ready) ? "" : Number(delay.value) + duration >= MINUTES_A_DAY ? t.day
        : t.ready(clock(ready % MINUTES_A_DAY), ready >= MINUTES_A_DAY);
      set(delayNote, note);
      delayNote.hidden = !note;
    } else {
      laterFor = null;
    }

    // Keeping warm afterwards: one saved setting for every program that may, hidden while the cooker is busy.
    // A choice on its way to the gateway stays shown until the gateway has taken it or put it back.
    warmthField.hidden = !(program && program.warm_after && !cooking);
    if (!warmthField.hidden) {
      warmth.value = (warmthPending ?? view.auto_keep_warm) === false ? "off" : "on";
      warmth.disabled = busy || lost;
    }

    stop.hidden = !(!away && state && (cooking || state.keep_warm));
    stop.disabled = busy;
    start.disabled = busy || away || !state || cooking || !program;
    const note = lost ? "" : cooking ? t.whileCooking : away ? t.whileAway : "";
    set(blocked, note);
    blocked.hidden = !note;

    // The dish of the program on show. It is written out afresh for another program, another bowl.
    const dish = program ? book && book.recipes[program.id] : null;
    recipeBlock.hidden = !dish;
    if (dish) {
      set(byId("recipe-kind"), t.recipe);
      set(byId("ingredients-title"), t.ingredients);
      set(byId("steps-title"), t.steps);
      set(byId("recipe-untested"), t.untested);
    }
    const key = dish ? `${program.id}|${book.language}|${book.bowl}` : "";
    if (dish && key !== shownRecipe) {
      shownRecipe = key;
      set(byId("recipe-title"), dish.title);
      set(byId("recipe-sub"), [book.bowl, dish.servings].filter(Boolean).join(" · "));
      byId("ingredients").replaceChildren(...dish.ingredients.map((line) => {
        const row = document.createElement("li"), name = document.createElement("span");
        name.textContent = line.name;
        if (line.note) {
          const note = document.createElement("span");
          note.className = "note";
          note.textContent = line.note;
          name.append(note);
        }
        const amount = document.createElement("span");
        amount.className = "amount";
        amount.textContent = line.amount;
        row.append(name, amount);
        return row;
      }));
      byId("steps").replaceChildren(...dish.steps.map((step) => {
        const row = document.createElement("li");
        row.textContent = step;
        return row;
      }));
      set(byId("recipe-note"), dish.note || "");
      byId("recipe-note").hidden = !dish.note;
    }
  }

  async function loadRecipes(language) {
    try {
      const response = await fetch("/api/recipes", { cache: "no-store", headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(String(response.status));
      book = await response.json();
      booked = language;
      render();
    } catch (error) {
      // The next poll asks again; what was read before stays on show.
    }
  }

  // Sends one command; true when the gateway took it.
  async function send(command, done) {
    busy = true;
    set(message, "");
    render();
    let note = done, taken = false;
    try {
      const response = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(command),
      });
      const body = await response.json().catch(() => null);
      if (response.ok && body && body.status === "ok") {
        taken = true;
        if (body.state) {
          view.state = body.state;
          view.reachable = true;
        }
        // The setting of keeping warm afterwards, as the gateway now holds it.
        if (typeof body.auto_keep_warm === "boolean") view.auto_keep_warm = body.auto_keep_warm;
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
    return taken;
  }

  select.addEventListener("change", () => {
    chosen = select.value;
    render();
  });
  // The ready time under the delay follows what is typed, without waiting for the next poll.
  for (const field of [minutes, delay]) field.addEventListener("input", render);
  // The choice of keeping warm afterwards is saved by the gateway at once, for every program to come.
  warmth.addEventListener("change", async () => {
    const on = warmth.value === "on";
    warmthPending = on;
    try {
      await send({ action: "settings", auto_keep_warm: on }, t.warmthSaved(on));
    } finally {
      // The gateway's answer has replaced the setting, or the choice falls back to what was saved.
      warmthPending = null;
      render();
    }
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
    const manual = program.temperature_min < program.temperature_max;
    if (program.temperature_min !== undefined) {
      // The hold sets its temperature itself; the multicooker too, the other recipes keep theirs.
      const water = manual ? Number(heat.value) : program.temperature_min;
      if (manual && !(heat.value.trim() && heat.checkValidity())) {
        set(message, t.failure(t.failed.temperature));
        return;
      }
      const start = program.id === "hold" ? { action: "hold", temperature: water, minutes: wanted }
        : { action: "start", profile: program.id, minutes: wanted, ...(manual ? { temperature: water } : {}) };
      send(start, t.started(program.name, `${water} ${t.degrees}, ${length(wanted)}`));
      return;
    }
    const later = delayField.hidden ? "" : delay.value.trim();
    const duration = open ? wanted : program.minutes;
    const ready = readyMinute(duration);
    // No number, or a delay that does not fit in a day with the program.
    const fits = Number.isInteger(ready) && Number(later) + duration < MINUTES_A_DAY;
    if (later && !fits) {
      set(message, t.failure(Number.isInteger(ready) ? t.failed.day : t.failed.delay));
      return;
    }
    send(
      {
        action: "start", profile: program.id, ...(open ? { minutes: wanted } : {}),
        ...(later ? { delay: Number(later) } : {}),
        // What the field of keeping warm shows is what goes: the gateway goes by it for this start.
        ...(!warmthField.hidden ? { auto_keep_warm: warmth.value === "on" } : {}),
      },
      t.started(program.name, later ? t.later(length(Number(later)))
        : open && wanted !== program.minutes ? length(wanted) : ""),
    );
  });
  stop.addEventListener("click", () => send({ action: "stop" }, t.stopped));
  setupRetry.addEventListener("click", async () => {
    setupRetry.disabled = true;
    try {
      const response = await fetch("/api/setup", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: "{}",
      });
      const body = await response.json().catch(() => null);
      if (response.ok && body && body.setup) {
        view.setup = body.setup;
        render();
      }
    } catch (error) {
      // The next poll brings the state all the same.
    }
    setupRetry.disabled = false;
  });

  async function poll() {
    try {
      const response = await fetch("/api/state", { cache: "no-store", headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(String(response.status));
      view = await response.json();
      lost = false;
      t = TEXT[view.language] || TEXT.ru;
      // While the sign-in is shown there are no programs to list; they come with the cooker.
      if (built !== view.language && !view.setup) buildPrograms();
      if (booked !== view.language && !view.setup) loadRecipes(view.language);
      set(byId("name"), view.name);
      document.title = view.name;
    } catch (error) {
      lost = true;
    }
    set(link, lost ? t.noBridge : view.setup ? t.setup
      : view.reachable === false ? t.away : view.state ? t.online : t.connecting);
    render();
    setTimeout(poll, POLL_SECONDS * 1000);
  }

  progress.style.strokeDasharray = RING.toFixed(1);
  buildCoil();
  poll();
})();
