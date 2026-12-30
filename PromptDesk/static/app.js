"use strict";
// 所有檔案與模型文字都用 textContent 放進頁面，不當成 HTML 執行。

const $ = (id) => document.getElementById(id);
const S = {
  items: [], byId: new Map(), sets: [], settings: {}, conversations: [], conv: null,
  models: { models: [], loaded: [] }, once: [], images: [], docs: [], video: null, guide: null, usage: null,
  type: "skill", tag: "", open: new Set(), busy: false, busyKey: "", pinned: true,
  entries: {}, // 組合用到的資料庫條目
  db: { scope: "", concepts: null, data: null, rows: [], wait: "", turn: 0 },
  translations: new Map(), // 還沒重新整理網頁前，關掉檔案再打開仍看得到譯文
};
const TYPES = [["skill", "技能"], ["ref", "參考"], ["database", "資料庫"], ["hidden", "隱藏"]];
const KIND = { rules: "固定規則", main: "主技能", ref: "參考", card: "交接卡", history: "對話紀錄", input: "這次輸入", image: "圖片", doc: "附件" };
const MAX_IMAGES = 4, MAX_PIXELS = 1600000; // 再大也看不出更多細節，只會用掉更多 token
const LOOK_TAG = "看圖";
// 資料庫條目的編號是「檔案::標題」
const fileOf = (id) => id.split("::")[0];
const titleOf = (id) => S.byId.get(id)?.title || id.split("::").slice(1).join("::") || id;
const shortName = (model) => (model || "").split("/").pop();
const num = (n) => Math.round(n || 0).toLocaleString("en-US");
const gb = (mb) => (mb / 1024).toFixed(1) + " GB";

function el(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k.startsWith("aria-") || k.startsWith("data-") || k === "role" || k === "for") node.setAttribute(k, v);
    else node[k] = v;
  }
  node.append(...kids.flat().filter((x) => x !== null && x !== undefined && x !== false));
  return node;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 7000);
}

/** 送出要求；連不上或伺服器拒絕時，丟出看得懂的錯誤。 */
async function reach(path, options) {
  let res;
  try { res = await fetch(path, options); } catch { throw new Error("連不上 PromptDesk 程式。請確認啟動它的視窗還開著。"); }
  if (res.ok) return res;
  const data = await res.json();
  throw Object.assign(new Error(data.error || "發生錯誤。"), { code: data.code });
}
const jsonPost = (body) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const api = async (path, body) => (await reach(path, body === undefined ? {} : jsonPost(body))).json();
// 事件處理的共同外框：出錯時告訴使用者，而不是默默失敗
const guard = (fn) => async (...args) => {
  try { return await fn(...args); } catch (e) { toast(e.message); }
};

async function* stream(path, body) {
  const res = await reach(path, jsonPost(body));
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { value, done } = await reader.read();
    rest += value || "";
    const lines = rest.split("\n");
    rest = lines.pop();
    for (const line of lines) {
      if (!line) continue;
      const row = JSON.parse(line);
      if (row.t === "error") throw Object.assign(new Error(row.message), { code: row.code });
      yield row;
    }
    if (done) return;
  }
}

// ------------------------------------------------------------ 版面：左右寬度與文字大小
const SIZES = [12, 13, 14, 15, 16, 18, 20, 22, 24, 28, 32], LAYOUT = { left: 300, right: 320, text: 15, theme: "" };
const MIN_SIDE = 220, MIN_TALK = 380, GRIPS = 16;
let layout = { ...LAYOUT };
try { layout = { ...LAYOUT, ...JSON.parse(localStorage.getItem("layout")) }; } catch { /* 存檔壞掉就用預設 */ }
const saveLayout = () => localStorage.setItem("layout", JSON.stringify(layout));
const between = (n, lo, hi) => Math.max(lo, Math.min(hi, n));

/** 視窗變小時只縮目前顯示的寬度，記住的寬度不變。 */
function shownWidths() {
  const room = innerWidth - GRIPS - MIN_TALK;
  const left = between(layout.left, MIN_SIDE, Math.max(MIN_SIDE, room - MIN_SIDE));
  return { left, right: between(layout.right, MIN_SIDE, Math.max(MIN_SIDE, room - left)), room };
}
function applyLayout() {
  const w = shownWidths(), desk = document.querySelector(".desk");
  for (const side of ["left", "right"]) {
    desk.style.setProperty("--" + side, w[side] + "px");
    const grip = $(side === "left" ? "gripLeft" : "gripRight");
    grip.setAttribute("aria-valuemin", MIN_SIDE);
    grip.setAttribute("aria-valuemax", w.room - (side === "left" ? w.right : w.left));
    grip.setAttribute("aria-valuenow", w[side]);
  }
  document.documentElement.style.setProperty("--text", layout.text + "px");
  document.documentElement.style.colorScheme = layout.theme; // 空白時照 app.css 的設定，跟隨系統
  $("theme").value = layout.theme;
  for (const b of document.querySelectorAll("[data-size]")) {
    const up = +b.dataset.size > 0;
    b.title = `${up ? "放大" : "縮小"}文字，目前 ${layout.text}px`;
    b.setAttribute("aria-label", b.title);
    b.disabled = layout.text === SIZES.at(up ? -1 : 0);
  }
  scrollDown(); // 原本在最底下的話，重新排版後仍留在最底下
}
function setWidth(side, value) {
  const w = shownWidths();
  layout[side] = Math.round(between(value, MIN_SIDE, w.room - w[side === "left" ? "right" : "left"]));
  applyLayout();
}
function setupGrip(id, side) {
  const grip = $(id), sign = side === "left" ? 1 : -1;
  let from = null;
  grip.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    grip.setPointerCapture(e.pointerId);
    grip.classList.add("drag");
    from = { x: e.clientX, width: shownWidths()[side] };
  });
  grip.addEventListener("pointermove", (e) => { if (from) setWidth(side, from.width + sign * (e.clientX - from.x)); });
  grip.addEventListener("lostpointercapture", () => { from = null; grip.classList.remove("drag"); saveLayout(); });
  grip.addEventListener("dblclick", () => { setWidth(side, LAYOUT[side]); saveLayout(); });
  grip.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: -20, ArrowRight: 20 }[e.key];
    if (!step) return;
    e.preventDefault();
    setWidth(side, shownWidths()[side] + sign * step);
    saveLayout();
  });
}
const sizeButtons = () => el("span", { class: "sizes", role: "group", "aria-label": "文字大小" },
  el("button", { type: "button", "data-size": "-1", textContent: "A-" }), el("button", { type: "button", "data-size": "1", textContent: "A+" }));
document.addEventListener("click", (e) => {
  const step = +e.target.closest("[data-size]")?.dataset.size;
  if (!step) return;
  layout.text = SIZES[between(SIZES.findIndex((n) => n >= layout.text) + step, 0, SIZES.length - 1)];
  applyLayout();
  saveLayout();
});

// ------------------------------------------------------------ 游標說明
// 每一段是文字，或 [粗體小標, 文字]。按鈕用 data-tip 指定要顯示哪一則。
const TIPS = {
  newConv: [
    "開一個空白的對話。原本的對話已經自動存檔，隨時能從左邊的選單切回去。",
    ["會沿用", "目前選的主技能、參考和模型。"],
    ["不會帶過去", "舊對話、交接卡、附件。"],
    ["適合", "換一支新影片，或接下來和前面的討論無關。舊內容不再占用 token，模型也不會被影響。"],
    ["想接著做同一件事", "對話太長時，改按右下角的「帶著開新對話」，交接卡和附件會一起帶走。"],
  ],
  exportConv: [
    "把目前這個對話存成一個 .zip 檔，下載到瀏覽器的下載資料夾。適合備份、搬到另一台電腦，或交給別人。",
    ["裡面有", "全部對話、交接卡、圖片、影片截圖、附件，以及選了哪些檔案。"],
    ["直接閱讀", "解壓縮後打開「對話.md」，圖片放在旁邊的 images 資料夾。"],
    ["不包含", "主技能和參考的 .md 原文（只記檔名）、原始影片、輸入框裡還沒送出的內容。"],
    ["分享前請留意", "檔案沒有加密。附件全文、圖片和模型的思考過程都在裡面。"],
    ["要備份全部對話", "直接複製 PromptDesk 的 data 資料夾比較快。"],
  ],
  importConv: [
    "讀取「匯出對話」產生的 .zip，還原成一個新的對話，可以接著聊。",
    ["怎麼用", "按這裡選檔，不用先解壓縮。1 GB 以內。"],
    ["不會覆蓋", "原有的對話都不變。名稱相同時，新的那個會加上「（匯入）」。同一個檔案匯入兩次，就會有兩個對話。"],
    ["會還原", "全部對話、交接卡、圖片、影片截圖、附件和選用的檔案。"],
    ["缺少檔案時", "主技能和參考要這台電腦也有，而且放在相同的資料夾。少了哪些會列出來，放好後按「重新掃描」，或改選其他檔案。"],
  ],
  attachDoc: [
    "附上文字檔讓模型讀，例如劇本、字幕、分鏡表、商品資料或 ComfyUI 的設定檔。",
    ["怎麼附", "按這裡選檔，或把檔案拖進對話區。一次最多 5 份，每份 2 MB 以內。"],
    ["可用格式", ".txt .md .json .yaml .csv .tsv .srt .vtt .xml .html .ini .log 和程式碼等，其他純文字檔可以用拖的。Big5 等舊編碼會自動辨認。"],
    ["不能用", "Word、Excel、PDF。請先另存成 .txt 或 .csv。"],
    ["送出後", "內容會留在這個對話，每一句都一起送出，所以可以一直接著問。右邊「這次會送出」列出每份占多少 token，按 × 就不再送出。"],
    ["更新內容", "再附一次同名的檔案，會取代舊的那份。"],
    ["常用的檔案", "放進資料夾後按「重新掃描」，就能在左邊勾選，或在輸入框打 @ 只用在一句。"],
  ],
  attach: [
    "附上圖片，由看圖模型先寫成文字，再交給上方的模型寫稿。",
    ["怎麼附", "按這裡選檔、把圖片拖進來，或在輸入框按 Ctrl+V 貼上截圖。一次最多 4 張，依順序稱為圖1、圖2。"],
    ["看完接著寫", "勾選「看完後由上方的模型接著寫」，並在輸入框寫需求，例如「照圖1的光線寫一支 10 秒廣告」。"],
    ["只看圖", "不寫需求，或取消勾選，就只留下圖片分析。之後不附圖直接說話，上方的模型會接手。"],
    ["看圖方式", "預設是一般描述。標籤有「看圖」的檔案會出現在選單，可以改用它的格式。"],
    ["之後追問", "圖片只送一次，後面的對話只帶文字分析。要問沒寫到的細節，點對話裡的縮圖，按「再附到下一句」。"],
    ["時間", "兩個模型要輪流載入，換一次約需一到幾分鐘。"],
  ],
  attachVideo: [
    "附上一支影片，程式自動找出每個鏡頭、截圖，再由看圖模型逐鏡說明。影片只在這台電腦處理，不會上傳。",
    ["怎麼附", "按這裡選檔，或把影片拖進對話區。一次一支，2 GB 以內。常見的 MP4、MOV、WebM、MKV、AVI 都可以。"],
    ["送出前", "先看截好的鏡頭，不要的按 × 拿掉。影片很長時，在「從…到…」填時間，只看需要的一段。一次最多看 10 分鐘、40 段。"],
    ["只看影片", "不寫需求直接送出，就會列出每個鏡頭的代表畫面和說明。"],
    ["看完接著寫", "勾選「看完後由上方的模型接著寫」，並寫需求，例如「照這支影片的節奏，改寫成咖啡廣告的分鏡提示詞」。"],
    ["截圖怎麼用", "在鏡頭旁按「附到下一句」就能拿去寫稿；點截圖可以放大或下載，當成生成影片的參考圖。"],
    ["時間", "每個鏡頭約 5 到 10 秒，另外加上載入模型的時間。"],
    ["限制", "沒有分析聲音和對白。運鏡由程式量出推近、拉遠和平移的幅度；環繞、旋轉、手持晃動要自己確認。"],
  ],
  saveSet: [
    "把目前選的主技能和參考存成一個名稱，之後在左上角「組合」點一下就全部選好。",
    ["步驟", "先在左邊選主技能、勾參考，再按這裡取名。用同一個名稱再存一次，就會更新內容（會先問）。"],
    ["會存", "主技能、參考文件，以及從資料庫勾選的範例。"],
    ["不會存", "交接卡、附件、對話內容、模型設定。"],
    ["例子", "「商品廣告」＝廣告技能＋兩則手錶範例；「武俠短片」＝導演技能＋鏡頭語言參考。"],
    ["讀取最新內容", "組合只記住是哪些檔案。改了 .md，下一句就會用新的內容。"],
  ],
  makeCard: [
    "對話變長、快超過上限時，請模型把較舊的對話濃縮成一張交接卡，騰出空間繼續談。",
    ["步驟", "按下後模型會寫出草稿。檢查有沒有漏掉或寫錯，可以直接改，再按「套用」。按取消就什麼都不變。"],
    ["套用後", "舊對話不再送出，由交接卡代替。原文仍留在畫面上，可以按「恢復送出完整對話」還原。"],
    ["會保留", "最近幾輪原文、最新一份成稿（逐字照抄）、您決定的事、台詞和數字。附件不受影響，會繼續送出。"],
    ["什麼時候按", "右邊顯示「快滿了」，或模型開始忘記前面的決定。對話還很短時沒有東西可以整理。"],
    ["可以自己寫", "交接卡就是一段文字，每一句都會送出。想讓模型一直記得的事，直接打在下面即可。"],
  ],
  smart: [
    "請上方選的模型把需求拆成幾個重點，補上英文說法，再搜尋資料庫。",
    ["怎麼用", "在搜尋框寫需求，例如「雨夜的手錶廣告」。搜尋框空白時，會用下面輸入框寫的需求。"],
    ["為什麼要用", "多數範例是英文，只打中文容易漏掉。"],
    ["回到原本的字", "按旁邊的「只用原文找」。"],
  ],
  suggest: ["依照輸入框的需求，請模型從您的組合和技能裡建議一個。", ["步驟", "先在下面寫需求，再按這裡。看過理由後，按「套用」才會換上去。"]],
  unload: ["把模型移出顯示卡，讓出空間給 ComfyUI。", ["之後", "下次送出時會自動重新載入，需要等一下。對話不受影響。"]],
  "type-skill": [
    "技能：整套工作流程，一次選一個當主技能。",
    ["自動判斷", "檔名是 SKILL.md（或 SKILL.cn.md 等語言版本），或以 _SKILL.md 結尾。"],
  ],
  "type-ref": [
    "參考：補充知識，可以勾很多份，每一句都會送出。",
    ["自動判斷", "和 SKILL.md 同資料夾或在它底下的檔案；以及不符合其他三類的檔案。"],
  ],
  "type-database": [
    "資料庫：大量範例或素材，用搜尋挑出其中幾則，不會整份送出。",
    ["自動判斷", "不屬於任何技能，而且單檔超過 8,000 token；或所在的最上層資料夾沒有 SKILL.md、總量超過 50,000，而檔案放在子資料夾裡。有 prompt 欄位的 .json 案例清單也算。"],
  ],
  "type-hidden": [
    "隱藏：和寫提示詞無關的檔案，不會出現在搜尋和 @ 選單。",
    ["自動判斷", "檔名是 README、LICENSE、CHANGELOG、CONTRIBUTING、SECURITY、NOTICE 等，或檔名結尾是「更新歷程」。"],
    ["改分類", "點任何一個檔名，在「種類」選單改。程式會記住，重新掃描也不會變回去。"],
  ],
};
let tipFor = null, tipTimer;
function hideTip() {
  clearTimeout(tipTimer);
  tipFor?.removeAttribute("aria-describedby");
  tipFor = null;
  if ($("tip").matches(":popover-open")) $("tip").hidePopover();
}
function showTip(button) {
  const box = $("tip"), at = button.getBoundingClientRect(), gap = 8;
  if (!button.isConnected || !at.width) return hideTip();
  box.replaceChildren(...TIPS[button.dataset.tip].map((p) => (Array.isArray(p) ? el("p", {}, el("b", { textContent: p[0] + "：" }), p[1]) : el("p", { textContent: p }))));
  button.setAttribute("aria-describedby", "tip");
  box.showPopover();
  const w = box.offsetWidth, h = box.offsetHeight, below = at.bottom + gap;
  // 放得下就放下面，不然放上面；再不行就貼著視窗邊緣，並避開按鈕
  const top = below + h <= innerHeight - gap ? below : at.top - gap - h;
  const fits = top >= gap;
  box.style.top = (fits ? Math.min(top, innerHeight - gap - h) : gap) + "px";
  box.style.left = between(fits ? at.left : at.right + gap + w <= innerWidth ? at.right + gap : at.left - gap - w, gap, innerWidth - w - gap) + "px";
}
function planTip(button, wait) {
  if (button === tipFor) return;
  hideTip();
  if (!button) return;
  tipFor = button;
  tipTimer = setTimeout(() => showTip(button), wait);
}
document.addEventListener("pointerover", (e) => { if (e.pointerType !== "touch") planTip(e.target.closest?.("[data-tip]") || null, 400); });
document.addEventListener("focusin", (e) => { if (e.target.matches?.("[data-tip]:focus-visible")) planTip(e.target, 400); });
document.addEventListener("focusout", hideTip);
document.addEventListener("pointerdown", hideTip);
document.addEventListener("keydown", (e) => { if (e.key !== "Tab") hideTip(); });
addEventListener("blur", hideTip);

// ------------------------------------------------------------ 對話框
function dialog(title, body, buttons, { tools = [], head = [], wide = false } = {}) {
  return new Promise((resolve) => {
    $("dialogTitle").textContent = title;
    $("dialogHead").replaceChildren(...head);
    $("dialogBody").replaceChildren(...[body].flat());
    $("dialogActions").replaceChildren(...tools, ...buttons.map(([label, value, cls]) =>
      el("button", { value, class: cls || "", textContent: label })));
    const d = $("dialog");
    d.className = wide ? "wide" : "";
    d.returnValue = "";
    d.onclose = () => resolve(d.returnValue);
    d.showModal();
  });
}
const confirmBox = async (title, text, yes) =>
  (await dialog(title, el("p", { textContent: text }), [["取消", ""], [yes, "yes", "primary"]])) === "yes";
async function askText(title, label, value = "") {
  const input = el("input", { type: "text", value, maxLength: 60 });
  const done = dialog(title, el("label", { class: "field" }, el("span", { textContent: label }), input), [["取消", ""], ["確定", "yes", "primary"]]);
  input.addEventListener("keydown", (e) => {
    // 表單的第一個按鈕是取消，所以 Enter 要自己處理；選字中的 Enter 不算
    if (e.key === "Enter") {
      e.preventDefault();
      if (!e.isComposing) $("dialog").close("yes");
    }
  });
  input.focus();
  input.select();
  return (await done) === "yes" ? input.value.trim() : "";
}

// ------------------------------------------------------------ 載入
function takeState(state) {
  S.items = state.items;
  S.byId = new Map(state.items.map((i) => [i.id, i]));
  S.sets = state.sets;
  S.settings = state.settings;
  S.entries = state.entries;
  S.conversations = state.conversations;
}
async function refresh() {
  takeState(await api("/api/state"));
  renderAll();
}
async function loadModels() {
  S.models = await api("/api/models");
  const names = S.models.models.map((m) => m.name);
  if (S.models.online && names.length && !names.includes(S.settings.model)) {
    // 第一次使用：挑檔案最小、最可能放得進顯示卡的
    const small = [...S.models.models].sort((a, b) => a.size - b.size)[0].name;
    takeState(await api("/api/settings", { model: small }));
  }
  const eyes = S.models.models.filter((m) => m.vision);
  if (eyes.length && !eyes.some((m) => m.name === S.settings.vision_model)) {
    // 優先挑專門看圖的小模型（名稱通常有 VL）
    const best = [...eyes].sort((a, b) => /vl/i.test(b.name) - /vl/i.test(a.name) || a.size - b.size)[0].name;
    takeState(await api("/api/settings", { vision_model: best }));
  }
  renderTop();
  renderLook();
}
async function openConv(id) {
  S.conv = await api("/api/conv?id=" + encodeURIComponent(id));
  localStorage.setItem("conv", id);
  S.once = [];
  S.images = [];
  S.docs = [];
  dropClip();
  S.guide = null;
  S.pinned = true;
  $("card").value = S.conv.card;
  renderAll();
}
async function newConv(from) {
  const conv = await api("/api/conv/new", from ? { from } : {});
  await refresh();
  await openConv(conv.id);
  $("input").focus();
}

// ------------------------------------------------------------ 上方列
function renderTop() {
  const m = S.models, s = S.settings;
  const listing = m.online === undefined ? "" : JSON.stringify([m.online, m.models]);
  if ($("model").dataset.listing !== listing) { // 沒變就不重畫，避免打開的選單被關掉
    $("model").dataset.listing = listing;
    $("model").replaceChildren(...m.models.map((x) => el("option", { value: x.name, textContent: `${x.name}（${gb(x.size)}）` })));
    if (!m.models.length) $("model").append(el("option", { textContent: m.online === undefined ? "讀取中…" : m.online ? "沒有已安裝的模型" : "Ollama 沒有開啟" }));
  }
  if (m.models.length) $("model").value = s.model;
  const sizes = [...new Set([8192, 16384, 24576, 32768, 65536, s.num_ctx])].filter(Boolean).sort((a, b) => a - b);
  if ($("ctx").dataset.listing !== String(sizes)) {
    $("ctx").dataset.listing = String(sizes);
    $("ctx").replaceChildren(...sizes.map((n) => el("option", { value: n, textContent: n / 1024 + "k" })));
  }
  $("ctx").value = s.num_ctx;
  const current = m.models.find((x) => x.name === s.model);
  $("thinkLabel").hidden = !current?.thinking;
  $("think").checked = !!s.think;
  const loaded = m.loaded.find((x) => x.name === s.model);
  const bits = [];
  if (m.loaded.length) bits.push(loaded ? `模型已載入，${loaded.gpu_percent}% 在顯示卡` : m.loaded.some((x) => x.name === s.vision_model) ? "看圖模型已載入" : `已載入其他模型：${shortName(m.loaded[0].name)}`);
  if (m.gpu_free !== null && m.gpu_free !== undefined) bits.push(`顯示卡剩 ${gb(m.gpu_free)}`);
  if (m.ram_free) bits.push(`記憶體剩 ${gb(m.ram_free)}`);
  $("memory").textContent = bits.join("　");
  $("unload").disabled = !m.loaded.length || S.busy;
  let warn = "";
  if (m.online === false) warn = m.error;
  else if (current && !loaded && m.gpu_free !== null && !m.loaded.length) {
    // 實測過：ComfyUI 占滿時仍載得進去，Windows 會把它的部分換到主記憶體，只是第一次要等幾分鐘
    if (m.gpu_free < current.size)
      warn = `顯示卡目前剩 ${gb(m.gpu_free)}，模型需要約 ${gb(current.size)}。可以直接送出，其他程式會自動讓出空間，但第一次載入可能要幾分鐘。`;
  } else if (loaded && loaded.gpu_percent < 95) warn = `模型只有 ${loaded.gpu_percent}% 在顯示卡，其餘用 CPU 計算，會比較慢。可以調低 context，或釋放其他程式的顯示記憶體。`;
  $("warning").textContent = warn;
  $("warning").hidden = !warn;
}

// ------------------------------------------------------------ 左側
const selection = () => S.conv?.selection || { main: null, refs: [] };
const sameSet = (s) => {
  const now = selection();
  return s.main === now.main && s.refs.length === now.refs.length && s.refs.every((r) => now.refs.includes(r));
};
const siblings = (id) => S.byId.get(id)?.variants || [];

const select = guard(async (next) => {
  if (!S.conv) return;
  S.conv = await api("/api/conv/edit", { id: S.conv.id, selection: next });
  renderLeft();
  renderLook();
  renderUsage();
});
function setMain(id) {
  const now = selection(), group = siblings(id);
  return select({ main: id, refs: now.refs.filter((r) => r !== id && !group.includes(r)) });
}
function toggleRef(id, on) {
  const now = selection(), group = siblings(id);
  const refs = now.refs.filter((r) => r !== id && !(on && group.includes(r)));
  return select({ main: now.main === id ? null : now.main, refs: on ? [...refs, id] : refs });
}

function renderSets() {
  $("sets").replaceChildren(...S.sets.map((s) => {
    const files = [s.main, ...s.refs].filter(Boolean);
    const known = (f) => S.byId.get(f) || S.entries[f];
    const lost = files.filter((f) => !known(f));
    const total = files.reduce((n, f) => n + (known(f)?.tokens || 0), 0);
    return el("li", { class: sameSet(s) ? "on" : "" },
      el("button", {
        class: "pick", title: files.join("\n"), "aria-pressed": String(sameSet(s)),
        onclick: () => {
          if (lost.length) toast("這個組合有檔案不見了：" + lost.join("、"));
          select({ main: s.main, refs: s.refs });
        },
      }, el("span", { textContent: s.name + (lost.length ? "（缺檔案）" : "") }), el("span", { class: "num", textContent: num(total) })),
      el("button", {
        class: "x", textContent: "×", title: "刪除組合", "aria-label": `刪除組合 ${s.name}`,
        onclick: guard(async () => {
          if (!(await confirmBox("刪除組合", `要刪除「${s.name}」嗎？裡面的檔案不受影響。`, "刪除"))) return;
          takeState(await api("/api/sets/delete", { name: s.name }));
          renderLeft();
        }),
      }));
  }));
  if (!S.sets.length) $("sets").append(el("li", { class: "note", textContent: "還沒有組合。選好檔案後按右側「存成組合」。" }));
}

const matches = (item, q) =>
  (!S.tag || item.tags.includes(S.tag)) &&
  (!q || `${item.id} ${item.title} ${item.heading} ${item.description} ${item.tags.join(" ")}`.toLowerCase().includes(q));

/** 同一份檔案的中英文版只顯示一列。 */
function pickVariant(item, list) {
  if (!item.variants.length) return item;
  const now = selection();
  const chosen = item.variants.find((v) => v === now.main || now.refs.includes(v)) || S.lang?.[item.group];
  const inList = item.variants.filter((v) => list.has(v));
  const speaks = (lang) => inList.find((v) => S.byId.get(v).lang === lang);
  const id = inList.includes(chosen) ? chosen : speaks("繁中") || speaks("中文") || inList[0];
  return S.byId.get(id);
}

function fileRow(item, child) {
  const now = selection();
  const isMain = now.main === item.id, isRef = now.refs.includes(item.id);
  const skill = item.type === "skill";
  const refs = skill && !child ? S.items.filter((r) => r.type === "ref" && r.skill_dir === item.skill_dir && r.skill_dir) : [];
  const sub = el("div", { class: "sub" });
  if (item.variants.length) for (const v of item.variants) {
    const other = S.byId.get(v);
    sub.append(el("button", {
      class: "lang", textContent: other.lang, "aria-pressed": String(v === item.id), title: other.id,
      onclick: () => {
        (S.lang ||= {})[item.group] = v;
        if (isMain) setMain(v); else if (isRef) toggleRef(v, true); else renderFiles();
      },
    }));
  }
  if (refs.length) sub.append(el("button", {
    class: "quiet", textContent: `${S.open.has(item.skill_dir) ? "收合" : "展開"}參考 ${refs.length} 份`, "aria-expanded": String(S.open.has(item.skill_dir)),
    onclick: () => { S.open.has(item.skill_dir) ? S.open.delete(item.skill_dir) : S.open.add(item.skill_dir); renderFiles(); },
  }));
  if (skill && now.main && !isMain) sub.append(el("button", {
    class: "quiet", textContent: isRef ? "取消參考" : "當參考", onclick: () => toggleRef(item.id, !isRef),
  }));
  if (item.count) sub.append(el("span", { textContent: `${num(item.count)} 則提示詞` }));
  if (isMain && !skill) sub.append(el("span", { class: "chip", textContent: "目前是主技能" }));
  for (const t of item.tags) sub.append(el("span", { class: "chip", textContent: t }));
  const box = skill
    ? el("input", { type: "radio", name: "main", checked: isMain, title: "設為主技能", "aria-label": `主技能：${item.title}`, onchange: () => setMain(item.id) })
    : el("input", { type: "checkbox", checked: isRef, disabled: !item.pickable, title: item.pickable ? "加入參考" : "檔案太大，請用上面的搜尋挑出需要的幾則", "aria-label": `參考：${item.title}`, onchange: (e) => toggleRef(item.id, e.target.checked) });
  const row = el("div", { class: "file" + (child ? " child" : "") }, box,
    el("button", { class: "name", textContent: item.title, title: item.id, onclick: () => showFile(item) }),
    el("span", { class: "num", textContent: num(item.tokens) }), sub.childNodes.length ? sub : null);
  return S.open.has(item.skill_dir) && refs.length ? [row, ...collapse(refs).map((r) => fileRow(r, true)).flat()] : [row];
}
function collapse(list) {
  const ids = new Set(list.map((i) => i.id)), seen = new Set(), out = [];
  for (const i of list) {
    if (seen.has(i.group)) continue;
    seen.add(i.group);
    out.push(pickVariant(i, ids));
  }
  return out;
}

function renderFiles() {
  const q = $("search").value.trim().toLowerCase();
  const counts = Object.fromEntries(TYPES.map(([k]) => [k, collapse(S.items.filter((i) => i.type === k)).length]));
  $("types").replaceChildren(...TYPES.map(([k, label]) => el("button", {
    textContent: `${label} ${counts[k]}`, "data-tip": "type-" + k, "aria-pressed": String(S.type === k), onclick: () => { S.type = k; renderFiles(); if (k === "database") lookUp(); },
  })));
  const data = S.type === "database", results = data && (q || S.db.concepts || S.db.scope);
  $("search").placeholder = data ? "搜尋提示詞內容，例如：雨夜 霓虹" : "搜尋檔名、說明、標籤";
  $("tags").hidden = !!results;
  if (results) return $("files").replaceChildren(...finder(), ...S.db.rows.map(entryRow), moreButton());
  const tags = [...new Set(S.items.flatMap((i) => i.tags))].sort((a, b) => a.localeCompare(b, "zh-Hant"));
  if (!tags.includes(S.tag)) S.tag = "";
  $("tags").replaceChildren(...tags.map((t) => el("button", {
    textContent: t, "aria-pressed": String(S.tag === t), onclick: () => { S.tag = S.tag === t ? "" : t; renderFiles(); },
  })));
  const rows = collapse(S.items.filter((i) => i.type === S.type && matches(i, q)));
  const out = data ? finder() : [];
  let last = null;
  for (const item of rows) {
    const where = S.type === "ref" && item.skill_dir ? item.skill_dir : item.folder || "（最上層）";
    if (where !== last) out.push(el("div", { class: "folder", textContent: where }));
    last = where;
    out.push(...fileRow(item));
  }
  if (!rows.length) out.push(el("p", { class: "note", textContent: q || S.tag ? "沒有符合的檔案。" : "這一類目前沒有檔案。" }));
  $("files").replaceChildren(...out);
}
const renderLeft = () => { renderSets(); renderFiles(); };

// ------------------------------------------------------------ 資料庫搜尋
/** 重新搜尋。沒有關鍵字時，用來取得各資料夾的數量。 */
const lookUp = guard(async (offset = 0) => {
  const db = S.db, turn = ++db.turn;
  const slow = setTimeout(() => { db.wait = "正在整理資料庫，第一次需要幾秒…"; renderFiles(); }, 500);
  try {
    const found = await api("/api/search", { q: $("search").value.trim(), concepts: db.concepts, scope: db.scope, offset });
    if (turn !== db.turn) return; // 較新的搜尋已經送出
    db.rows = offset ? [...db.rows, ...found.results] : found.results;
    db.data = found;
  } finally {
    clearTimeout(slow);
    if (turn === db.turn) { db.wait = ""; if (S.type === "database") renderFiles(); }
  }
});
let lookTimer;
function typed() {
  if (S.type !== "database") return renderFiles();
  S.db.concepts = null; // 模型補的關鍵字只適用於原來的需求
  clearTimeout(lookTimer);
  lookTimer = setTimeout(lookUp, 250);
}

/** 資料庫分頁最上面：模型搜尋、資料夾篩選、目前狀態。 */
function finder() {
  const db = S.db, d = db.data, q = $("search").value.trim(), active = q || db.concepts || db.scope;
  const chip = (scope, label, n) => el("button", {
    textContent: `${label} ${num(n)}`, "aria-pressed": String(db.scope === scope), onclick: () => { db.scope = scope; lookUp(); },
  });
  const all = d ? Object.values(d.counts).reduce((a, b) => a + b, 0) : 0;
  const folders = d ? Object.entries(d.counts) : [];
  if (d && db.scope && !(db.scope in d.counts)) folders.push([db.scope, 0]);
  const used = db.concepts?.map((c) => `${c.word}（${c.also.join("、")}）`).join("、");
  const status = db.wait || (!d ? "" : !active ? `共 ${num(d.all)} 則，繁體簡體都能找。也可以點上面的資料夾瀏覽。` : d.total ? `找到 ${num(d.total)} 則，最相關的在前面。` : "沒有找到。可以換個說法，或按「用模型找」補上英文。");
  return [el("div", { class: "finder" },
    el("div", { class: "row" }, el("button", { textContent: "用模型找", disabled: S.busy, "data-tip": "smart", onclick: smartSearch }),
      db.concepts ? el("button", { class: "quiet", textContent: "只用原文找", onclick: () => { db.concepts = null; lookUp(); } }) : null),
    folders.length ? el("div", { class: "chips" }, chip("", "全部", all), folders.map(([f, n]) => chip(f, f || "最上層", n))) : null,
    used ? el("p", { class: "note", textContent: "搜尋的關鍵字：" + used }) : null,
    el("p", { class: "note", role: "status", id: "dbStatus", textContent: status }))];
}
const smartSearch = guard(async () => {
  const typedNow = $("search").value, text = typedNow.trim() || $("input").value.trim();
  if (!text) { $("search").focus(); return toast("請先輸入要找什麼，或在下面的輸入框寫需求。"); }
  if (S.busy) return;
  const began = Date.now(), ready = S.models.loaded.some((m) => m.name === S.settings.model);
  const tick = () => {
    S.db.wait = `${ready ? "模型正在想關鍵字" : "正在載入模型，第一次可能要幾分鐘"}…已等 ${Math.round((Date.now() - began) / 1000)} 秒`;
    if ($("dbStatus")) $("dbStatus").textContent = S.db.wait;
  };
  busy(true, "search");
  renderFiles();
  tick();
  const clock = setInterval(tick, 1000);
  try {
    const { concepts } = await api("/api/search/terms", { text });
    if ($("search").value === typedNow) S.db.concepts = concepts; // 等待時改了搜尋字，就不套用舊需求的關鍵字
  }
  finally { clearInterval(clock); S.db.wait = ""; busy(false); renderFiles(); }
  await lookUp();
  loadModels().catch(() => {});
});
function moreButton() {
  const d = S.db.data;
  return d && S.db.rows.length < d.total ? el("button", { class: "more", textContent: `再顯示一些（還有 ${num(d.total - S.db.rows.length)} 則）`, onclick: () => lookUp(S.db.rows.length) }) : "";
}
function entryRow(x) {
  return el("div", { class: "file hit" },
    el("input", { type: "checkbox", checked: selection().refs.includes(x.id), title: "加入參考，每次都送出", "aria-label": `參考：${x.title}`, onchange: (e) => toggleRef(x.id, e.target.checked) }),
    el("button", { class: "name", textContent: x.title, title: x.names.join("\n"), onclick: () => showEntry(x) }),
    el("span", { class: "num", textContent: num(x.tokens) }),
    el("div", { class: "snip" }, x.snippet.map(([text, hit]) => (hit ? el("mark", { textContent: text }) : text))),
    el("div", { class: "sub" }, el("span", { textContent: [x.group, x.folder, x.lang].filter(Boolean).join(" · ") }),
      el("button", { class: "quiet", textContent: "只用在下一句", onclick: () => useOnce(x.id) })));
}
function useOnce(id) {
  if (!S.once.includes(id)) S.once.push(id);
  renderOnce();
  renderUsage();
  $("input").focus();
}
const showEntry = guard(async (x) => {
  const file = await api("/api/file?id=" + encodeURIComponent(x.id)), tr = translator(x, file), chosen = selection().refs.includes(x.id);
  const answer = await dialog(x.title, [
    el("p", { class: "note" }, [x.group, fileOf(x.id), `約 ${num(x.tokens)} token`].filter(Boolean).join("　"),
      /^https?:\/\//.test(x.url) ? ["　", el("a", { href: x.url, target: "_blank", rel: "noopener noreferrer", textContent: "看原始頁面" })] : null),
    el("div", { class: "docs" }, ...tr.parts, el("h3", { class: "sh", textContent: "原文" }), el("pre", { class: "sb", textContent: file.text, tabIndex: 0, autofocus: true })),
  ], [["關閉", ""], ["只用在下一句", "once"], [chosen ? "從參考移除" : "加入參考", "ref", "primary"]],
  { tools: [tr.go], head: [copyButton(file.body || file.text, "複製提示詞"), sizeButtons()], wide: tr.wide });
  tr.leave();
  if (answer === "once") useOnce(x.id);
  if (answer === "ref") await toggleRef(x.id, !chosen);
});

const minutes = (ms) => (ms < 60000 ? `${Math.max(1, Math.round(ms / 1000))} 秒` : `${Math.round(ms / 60000)} 分鐘`);

/** 檔案對話框裡的翻譯功能。回傳要放進對話框的元件。 */
function translator(item, file) {
  const old = S.translations.get(item.id);
  const kept = old?.source === file.text ? old : null; // 原文改過，舊譯文就不再適用
  const area = el("textarea", { class: "tb", "aria-label": "譯文", value: kept?.text || "" });
  const folder = el("input", { type: "text", value: kept?.folder || file.folder, title: "預設和原文同一個資料夾" });
  const name = el("input", { type: "text", value: kept?.name || file.translated });
  const save = el("button", { type: "button", class: "primary" });
  const go = el("button", { type: "button", class: "first" });
  const note = el("p", { class: "note", role: "status" });
  let running = false, replace = false, again = false;
  const say = (text, bad) => { note.textContent = text; note.classList.toggle("bad", !!bad); };
  const paint = () => {
    area.readOnly = running;
    save.disabled = running || !area.value.trim();
    save.textContent = replace ? "覆蓋同名檔案" : "儲存翻譯文件";
    go.disabled = false;
    go.textContent = running ? "停止翻譯" : again ? "確定重新翻譯" : area.value.trim() ? "重新翻譯" : "翻譯成繁體中文";
  };
  /** 原本在最底下就跟著往下捲，使用者往上看時不要拉走。 */
  const show = (text) => {
    const top = area.scrollTop, follow = area.scrollHeight - top - area.clientHeight < 40;
    area.value = text;
    area.scrollTop = follow ? area.scrollHeight : top;
  };
  const run = async () => {
    running = true;
    replace = again = false;
    busy(true, "translate");
    $("dialog").classList.add("wide");
    area.value = "";
    let done = "", live = "", queued = false, stage = null, writing = 0, end = null, problem = "";
    const began = Date.now(), ready = S.models.loaded.some((m) => m.name === S.settings.model);
    const tick = () => {
      const waited = `已等 ${Math.round((Date.now() - began) / 1000)} 秒`;
      if (!writing) return say(`${shortName(S.settings.model)} ${ready ? "正在讀原文" : "正在載入，第一次可能要幾分鐘"}…${waited}`);
      if (stage.of === 1) return say(`正在翻譯…${waited}`);
      // 用前面幾段的速度推算；剩不到 5 秒就不寫，反正不準
      const left = stage.at > 0.05 && stage.spent ? stage.spent / stage.at - (Date.now() - writing) : 0;
      say(`正在翻譯第 ${stage.n} 段，共 ${stage.of} 段${left > 5000 ? `，大約還要 ${minutes(left)}` : "…"}`);
    };
    const later = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; if (running) show(done + live); }); } };
    const clock = setInterval(tick, 1000);
    paint();
    tick();
    try {
      for await (const row of stream("/api/translate", { id: item.id })) {
        if (row.t === "stage") { stage = { ...row, spent: writing && Date.now() - writing }; tick(); }
        else if (row.t === "delta") { if (!writing) { writing = Date.now(); tick(); } live += row.text; later(); }
        else if (row.t === "piece") { done += row.text; live = ""; later(); }
        else if (row.t === "done") end = row;
      }
    } catch (e) { problem = e.message; }
    clearInterval(clock);
    show(done + live);
    running = false;
    busy(false);
    if (end && !end.stopped) {
      const doubt = end.doubt.length ? `第 ${end.doubt.join("、")} 段可能不完整或格式不同，請對照原文。` : "";
      say(`翻譯完成，用了 ${minutes(Date.now() - began)}。${doubt}可以直接修改，再按「儲存翻譯文件」。`);
      if (area.scrollHeight - area.scrollTop - area.clientHeight < 40) area.scrollTop = 0;
    } else {
      const far = stage && stage.of > 1 ? `停在第 ${stage.n} 段，共 ${stage.of} 段，` : "";
      say(problem ? `${problem}${done ? `（${far}後面還沒翻譯）` : ""}` : `已停止，${far}後面還沒翻譯。`, true);
    }
    paint();
    keep();
  };
  const keep = () => { if (area.value.trim()) S.translations.set(item.id, { source: file.text, text: area.value, folder: folder.value, name: name.value, note: note.textContent, bad: note.classList.contains("bad") }); };
  const store = async () => {
    if (save.disabled) return;
    save.disabled = true;
    try {
      const state = await api("/api/translate/save", { id: item.id, folder: folder.value, name: name.value, text: area.value, overwrite: replace });
      takeState(state);
      renderLeft();
      renderLook();
      replace = false;
      say(`已儲存：${state.saved}`);
    } catch (e) {
      replace = e.code === "exists";
      say(replace ? `${e.message}。再按一次會覆蓋，或改用別的檔名。` : e.message, true);
    }
    paint();
    keep();
  };
  go.onclick = guard(async () => {
    if (running) { go.disabled = true; return api("/api/stop", { id: "translate" }); }
    if (S.busy) return say("模型正在回覆對話，請等它完成再翻譯。", true);
    if (area.value.trim() && !again) { again = true; say("重新翻譯會取代左邊目前的譯文。"); return paint(); }
    await run();
  });
  save.onclick = store;
  area.oninput = () => { again = false; paint(); };
  for (const box of [folder, name]) {
    box.oninput = () => { replace = false; paint(); };
    box.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); if (!e.isComposing) store(); } }; // 否則會觸發「關閉」
  }
  if (kept) say(kept.note, kept.bad);
  paint();
  return {
    go, wide: !!kept,
    parts: [el("h3", { class: "th", textContent: "譯文" }), area, el("div", { class: "tf" },
      el("div", { class: "saveas" }, el("label", { class: "field" }, el("span", { textContent: "資料夾" }), folder), el("label", { class: "field" }, el("span", { textContent: "檔名" }), name), save), note)],
    leave() { if (running) api("/api/stop", { id: "translate" }).catch(() => {}); else keep(); },
  };
}

const showFile = guard(async (item) => {
  const file = await api("/api/file?id=" + encodeURIComponent(item.id));
  const tr = translator(item, file);
  const type = el("select", {}, TYPES.filter(([k]) => !item.count || k === "database" || k === "hidden").map(([k, label]) => el("option", {
    value: k, textContent: label + (k === item.auto_type ? "（自動判斷）" : ""), selected: k === item.type,
  })));
  const tags = el("input", { type: "text", value: item.tags.join("、"), placeholder: "例如：H3、廣告、分鏡" });
  tags.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); if (!e.isComposing) $("dialog").close("save"); }
  });
  const answer = await dialog(item.title, [
    el("p", { class: "note", textContent: `${item.id}　約 ${num(item.tokens)} token` }),
    el("div", { class: "fields" },
      el("label", { class: "field" }, el("span", { textContent: "種類" }), type),
      el("label", { class: "field" }, el("span", { textContent: "標籤（用頓號或逗號分開）" }), tags)),
    el("div", { class: "docs" }, ...tr.parts, el("h3", { class: "sh", textContent: "原文" }), el("pre", { class: "sb", textContent: file.text, tabIndex: 0, autofocus: true })),
  ], [["關閉", ""], ...(item.type === "skill" || !item.pickable ? [] : [["設為主技能", "main"]]), ["儲存分類", "save", "primary"]],
  { tools: item.count ? [] : [tr.go], head: [sizeButtons()], wide: tr.wide });
  tr.leave();
  if (answer === "main") return setMain(item.id);
  if (answer !== "save") return;
  const versions = S.byId.get(item.id)?.variants || []; // 剛存的譯文也要一起改
  const ids = versions.length ? versions : [item.id];
  takeState(await api("/api/classify", { ids, type: type.value, tags: tags.value.split(/[、,，]/) }));
  renderLeft();
  renderLook();
  renderUsage();
});

// ------------------------------------------------------------ 右側
let usageTimer, usageTurn = 0;
function renderUsage() {
  clearTimeout(usageTimer);
  usageTimer = setTimeout(guard(async () => {
    if (!S.conv) return;
    const turn = ++usageTurn;
    const u = await api("/api/assemble", draftBody());
    if (turn !== usageTurn) return; // 較新的計算已經送出
    S.usage = u;
    const over = u.total > u.limit;
    $("total").textContent = num(u.total);
    $("limit").textContent = `/ ${num(u.limit)} token 可用`;
    document.querySelector(".total").classList.toggle("over", over);
    const scale = Math.max(u.num_ctx, u.total + u.reserve);
    $("meter").replaceChildren(...u.parts.map((p) => el("i", {
      class: "k-" + p.kind, style: `width:${(100 * p.tokens) / scale}%`, title: `${KIND[p.kind]} ${num(p.tokens)}`,
    })), el("i", { class: "reserve", style: `width:${(100 * u.reserve) / scale}%`, title: `留給回覆 ${num(u.reserve)}` }));
    $("meter").setAttribute("aria-label", `已用 ${num(u.total)}，可用 ${num(u.limit)}`);
    const drop = (id) => { const n = selection(); select({ main: n.main === id ? null : n.main, refs: n.refs.filter((r) => r !== id) }); };
    $("parts").replaceChildren(...u.parts.map((p) => {
      if (p.kind === "doc") {
        const d = S.docs.find((x) => x.name === p.label) || { id: p.doc, name: p.label };
        return el("li", {}, el("i", { class: "dot k-doc" }),
          el("span", {}, el("button", { class: "name", textContent: d.name, title: "看內容", onclick: () => showDoc(d) }), el("small", { textContent: isPending(d) ? "附件　這次附上" : "附件　每一句都送出" })),
          el("span", { class: "num", textContent: num(p.tokens) }),
          el("button", { class: "x", textContent: "×", title: "不再送出", "aria-label": `不再送出 ${d.name}`, onclick: () => dropDoc(d) }));
      }
      const entry = p.id?.includes("::"); // 資料庫裡的其中一則
      const item = p.id && (S.byId.get(p.id) || (entry && { title: titleOf(p.id), folder: S.byId.get(fileOf(p.id))?.folder }));
      return el("li", {}, el("i", { class: "dot k-" + p.kind }),
        el("span", { title: p.id || "" }, item ? item.title : p.label, item ? el("small", { textContent: `${entry ? "資料庫" : KIND[p.kind]}　${item.skill_dir || item.folder}` }) : null),
        el("span", { class: "num", textContent: num(p.tokens) }),
        item ? el("button", { class: "x", textContent: "×", "aria-label": `移除 ${item.title}`, onclick: () => drop(p.id) }) : el("span"));
    }), ...u.missing.map((id) => el("li", {}, el("i", { class: "dot" }), el("span", { textContent: `找不到：${id}` }), el("span"),
      el("button", { class: "x", textContent: "×", "aria-label": `移除 ${id}`, onclick: () => {
        const doc = S.conv.docs?.find((d) => id === `附件「${d.name}」`);
        if (doc) return dropDoc(doc);
        S.once = S.once.filter((o) => o !== id); renderOnce(); drop(id);
      } }))));
    const canCard = S.conv.messages.length - S.conv.card_upto > 2 * S.settings.keep_turns;
    const advice = canCard ? "請按「整理舊對話」，或移除部分參考或附件。" : "請移除部分參考或附件，或調高 context。";
    const film = clipReady(), looks = S.images.length || film, only = looks && !writes(); // 這次只看圖
    const what = film ? "看影片" : "看圖";
    const plan = !looks ? "" : only ? (S.settings.handoff ? `還沒寫需求，所以這次只${what}。` : `這次只${what}。`) + (film ? "每個鏡頭分開看，以上是最大的一次。" : "") + "技能、交接卡和舊對話不會送出。" : `先由看圖模型${film ? "逐鏡說明" : "分析"}，再由上方的模型寫。以下是寫稿時的用量。`;
    $("usageNote").textContent = only ? (over ? (film ? "附件或 @ 的檔案太多，不能送出。請移除一些。" : "圖片或指引太多，不能送出。請減少圖片，或換較短的看圖方式。") : plan) : plan + (over ? "超過上限，不能送出。" + advice
      : u.total > u.limit * 0.8 ? "快滿了。" + advice
      : u.measured ? `另外留 ${num(u.reserve)} 給回覆。已用模型回報的數字校正。`
      : `另外留 ${num(u.reserve)} 給回覆。目前是估計值，第一次回覆後會校正。`);
    $("send").disabled = S.busy || over;
  }), 200);
}
function renderCard() {
  const c = S.conv;
  $("uncover").hidden = !c?.card_upto;
  $("cardNote").textContent = c?.card_upto
    ? `前 ${c.card_upto} 則對話已由交接卡代替，不再送出。原文仍保留在左邊。`
    : `每次都會一起送出。整理時會保留最近 ${S.settings.keep_turns} 輪原文。`;
}

// ------------------------------------------------------------ 對話
function inline(text) {
  const out = [];
  const re = /`([^`\n]+)`|\*\*([^*\n]+)\*\*/g;
  let at = 0;
  for (const m of text.matchAll(re)) {
    out.push(text.slice(at, m.index), m[1] !== undefined ? el("code", { textContent: m[1] }) : el("strong", { textContent: m[2] }));
    at = m.index + m[0].length;
  }
  out.push(text.slice(at));
  return out;
}
function copyButton(text, label = "複製") {
  return el("button", { type: "button", class: "quiet", textContent: label, onclick: async (e) => {
    const b = e.currentTarget;
    try { await navigator.clipboard.writeText(text); b.textContent = "已複製"; } catch { b.textContent = "複製失敗，請手動選取"; }
    setTimeout(() => (b.textContent = label), 1600);
  } });
}
/** 只支援常用的 Markdown：標題、清單、表格、粗體、程式碼區塊。 */
function markdown(text) {
  const out = [], lines = text.replace(/\r/g, "").split("\n");
  let i = 0;
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(/^\s*(`{3,}|~{3,})(.*)$/);
    if (fence) {
      const body = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[1]); i++) body.push(lines[i]);
      i++;
      const code = body.join("\n");
      out.push(el("div", { class: "draft" }, el("div", { class: "row" }, el("span", { textContent: /^(text|txt|markdown|md)?$/i.test(fence[2].trim()) ? "成稿" : fence[2].trim() }), copyButton(code)), el("pre", { textContent: code })));
      continue;
    }
    const head = line.match(/^(#{1,6})\s+(.*)$/);
    if (head) { out.push(el(head[1].length < 3 ? "h3" : "h4", {}, inline(head[2]))); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1] || "")) {
      const table = el("table", {}, el("tr", {}, cells(line).map((c) => el("th", {}, inline(c)))));
      for (i += 2; i < lines.length && /^\s*\|/.test(lines[i]); i++) table.append(el("tr", {}, cells(lines[i]).map((c) => el("td", {}, inline(c)))));
      out.push(table);
      continue;
    }
    const item = line.match(/^\s*([-*+]|\d+[.)])\s+(.*)$/);
    if (item) {
      const ordered = /\d/.test(item[1]);
      const list = el(ordered ? "ol" : "ul", ordered ? { start: parseInt(item[1], 10) } : {});
      for (; i < lines.length; i++) {
        const m = lines[i].match(/^\s*([-*+]|\d+[.)])\s+(.*)$/);
        if (m && /\d/.test(m[1]) === ordered) list.append(el("li", {}, inline(m[2])));
        else if (!m && /^\s{2,}\S/.test(lines[i])) list.lastChild.append(el("br"), ...inline(lines[i].trim()));
        else break;
      }
      out.push(list);
      continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push(el("hr")); i++; continue; }
    if (!line.trim()) { i++; continue; }
    const para = [];
    // 第一行一定要收下，否則遇到無法辨認的行會停在原地
    do { para.push(lines[i++]); } while (i < lines.length && lines[i].trim() && !/^\s*([-*+]\s|\d+[.)]\s|#{1,6}\s|`{3}|~{3}|\|)/.test(lines[i]));
    out.push(el("p", {}, inline(para.join("\n"))));
  }
  return out;
}

function messageNode(m, old, asked) {
  if (m.role === "user") {
    const names = (m.once || []).map((o) => "@" + titleOf(o)).join("　");
    const bubble = el("div", { class: "msg user" + (old ? " old" : "") },
      m.docs?.length ? el("div", { class: "chips" }, m.docs.map((d) => docChip(d))) : null,
      m.video ? el("div", { class: "chips" }, el("span", { class: "chip", textContent: `影片：${m.video.name}（${timeText(m.video.length)}，看 ${m.video.shots.length} 段）` })) : null,
      m.images?.length ? el("div", { class: "thumbs" }, m.images.map((p, n) => thumb(p, n, () => showImage(p)))) : null,
      m.text, names ? el("div", { class: "meta", textContent: names }) : null);
    return m.vision ? [bubble, seenBox(m.vision, old, m.video)] : bubble;
  }
  const notes = [];
  if (m.prompt_tokens) notes.push(`送出 ${num(m.prompt_tokens)}、回覆 ${num(m.answer_tokens)} token`);
  const film = m.looked && asked?.video;
  if (m.looked) notes.unshift(`由 ${shortName(m.model)} 看${film ? "截圖" : "圖"}`);
  if (m.cut) notes.push(film ? "有鏡頭的說明太長被截斷" : m.looked ? "圖片分析太長被截斷，請減少圖片或分次詢問" : "回覆太長被截斷，請調高 context 或要求分段");
  if (m.stopped) notes.push("沒有寫完");
  return el("div", { class: "msg" + (old ? " old" : "") },
    m.thinking ? el("details", { class: "think" }, el("summary", { textContent: "思考過程" }), el("div", { textContent: m.thinking })) : null,
    ...(film ? film.shots.map((s) => shotCard(film, s)) : markdown(m.text)),
    el("div", { class: "meta" }, copyButton(m.text, "複製全文"), el("span", { textContent: notes.join("　") })));
}
function seenBox(v, old, film) {
  return el("details", { class: "msg seen" + (old ? " old" : ""), open: !!film && !old },
    el("summary", { textContent: `${film ? `影片分析，${film.shots.length} 段` : "圖片分析"}（${shortName(v.model)}）${v.cut ? "，太長被截斷" : ""}` }),
    ...(film ? film.shots.map((s) => shotCard(film, s)) : markdown(v.text)), el("div", { class: "meta" }, copyButton(v.text, "複製分析")));
}
function renderLog() {
  const c = S.conv, out = [];
  if (!c) return;
  c.messages.forEach((m, i) => {
    if (i === c.card_upto && i) out.push(el("div", { class: "divider", textContent: "以上已整理進交接卡，不再送出" }));
    out.push(...[messageNode(m, i < c.card_upto, c.messages[i - 1])].flat());
  });
  if (!c.messages.length) out.push(el("div", { class: "empty" }, el("p", { textContent: "三步開始：" }), el("ol", {},
    el("li", { textContent: "左邊點一個組合，或在「檔案」選主技能、勾參考。" }),
    el("li", { textContent: "看右邊的用量，確認沒有超過上限。" }),
    el("li", { textContent: "在下面寫需求。不知道選什麼，先寫需求再按「幫我挑」。" }))));
  $("log").replaceChildren(...out);
  scrollDown();
}
function scrollDown() { if (S.pinned) $("log").scrollTop = $("log").scrollHeight; }

function renderConvs() {
  $("conv").replaceChildren(...S.conversations.map((c) =>
    el("option", { value: c.id, textContent: `${c.title}（${c.count / 2} 輪）`, selected: c.id === S.conv?.id })));
}
function renderOnce() {
  $("onceChips").replaceChildren(...S.once.map((id) => el("button", {
    type: "button", textContent: `@${titleOf(id)} ×`, title: `${id}\n只在這一句送出，點一下移除`,
    onclick: () => { S.once = S.once.filter((o) => o !== id); renderOnce(); renderUsage(); },
  })));
}
/** 目前輸入框裡的一切，用來計算用量和預覽。 */
const draftBody = () => ({
  id: S.conv.id, text: $("input").value, once: S.once, docs: S.docs.map(({ id, name, text }) => (text ? { name, text } : { id, name })),
  ...lookOptions(), images: S.images.map(({ w, h }) => ({ w, h })), video: clipBody(clipReady()),
});

// ------------------------------------------------------------ 附文件
const MAX_DOCS = 5, MAX_DOC_BYTES = 2000000;
const DOC_TYPES = "txt md markdown json jsonl yaml yml csv tsv srt vtt ass lrc xml html htm css js ts py sql sh bat ps1 ini cfg conf toml log rst tex fountain".split(" ");
const NOT_TEXT = {
  doc: "Word 文件", docx: "Word 文件", odt: "文書檔", rtf: "RTF 文件", pdf: "PDF", xls: "Excel 檔", xlsx: "Excel 檔", ods: "試算表", ppt: "簡報", pptx: "簡報",
  zip: "壓縮檔", "7z": "壓縮檔", rar: "壓縮檔", mp3: "音訊", wav: "音訊", safetensors: "模型檔", gguf: "模型檔",
};
const COMMON = new Set("的一是不了在人有我他這这中大來来上個个國国到說说們们為为子和你地出道也時时年得就那要下以生會会自著着去之過过家學学對对可她里後后小心多天而能好都然沒没日於于起還还發发成事只作當当想看文無无開开手用主行方又如前所本見见經经頭头面公同三已老從从動动兩两長长，。、；：？！「」（）");
/** 中文舊檔案常是 Big5（台灣的 Excel 存 CSV 也是）或 GB18030。兩種都讀得通時，選常用字比較多的。 */
function decode(raw) {
  const read = (label) => { try { return new TextDecoder(label, { fatal: true }).decode(raw); } catch { return null; } };
  if (raw[0] === 0xff && raw[1] === 0xfe) return read("utf-16le");
  if (raw[0] === 0xfe && raw[1] === 0xff) return read("utf-16be");
  if (raw.includes(0)) return null; // 純文字不會有這種位元組
  const utf8 = read("utf-8");
  if (utf8 !== null) return utf8;
  const score = (t) => [...t].filter((c) => COMMON.has(c)).length;
  return ["big5", "gb18030"].map(read).filter((t) => t !== null).sort((a, b) => score(b) - score(a))[0] ?? null;
}
async function readDoc(file) {
  const kind = NOT_TEXT[file.name.split(".").pop().toLowerCase()];
  if (kind) throw new Error(`「${file.name}」是 ${kind}，這裡只能附純文字。文件類可以先另存成 .txt 或 .csv 再附上。`);
  if (file.size > MAX_DOC_BYTES) throw new Error(`「${file.name}」太大（上限 2 MB）。請只留需要的部分。`);
  const text = decode(new Uint8Array(await file.arrayBuffer()));
  if (text === null) throw new Error(`「${file.name}」不是文字檔，或編碼無法辨認。請用記事本另存成 UTF-8 再試。`);
  if (!text.trim()) throw new Error(`「${file.name}」是空的。`);
  return { name: file.name, text };
}
const addDocs = guard(async (files) => {
  const conv = S.conv?.id;
  for (const f of files) {
    let d;
    try { d = await readDoc(f); } catch (e) { toast(e.message); continue; } // 一份壞掉不影響其他份
    if (S.conv?.id !== conv) return; // 處理期間換了對話
    const same = S.docs.findIndex((x) => x.name === d.name); // 同名的當成更新版
    if (same >= 0) S.docs[same] = d;
    else if (S.docs.length >= MAX_DOCS) { toast(`一次最多附 ${MAX_DOCS} 份文件。`); break; }
    else S.docs.push(d);
    renderDocs();
  }
  renderUsage();
  $("input").focus();
});
/** 選檔、拖放、貼上都走這裡，圖片、影片和文件自動分開。 */
function addFiles(files) {
  const films = [...files].filter(isVideo), list = [...files].filter((f) => !films.includes(f));
  const pics = list.filter((f) => f.type.startsWith("image/") && f.type !== "image/svg+xml"), rest = list.filter((f) => !pics.includes(f));
  if (films.length > 1) toast("一次只能附一支影片，先處理第一支。");
  if (films.length) addVideo(films[0]);
  if (rest.length) addDocs(rest);
  if (pics.length) addImages(pics);
}
const isPending = (d) => S.docs.includes(d);
const isActive = (d) => !!S.conv?.docs?.some((x) => x.id === d.id);
const dropDoc = guard(async (d) => {
  if (isPending(d)) S.docs = S.docs.filter((x) => x !== d);
  else {
    S.conv = await api("/api/conv/edit", { id: S.conv.id, docs: S.conv.docs.map((x) => x.id).filter((id) => id !== d.id) });
    renderLog();
  }
  renderDocs();
  renderUsage();
});
function docChip(d) {
  const waiting = isPending(d), on = waiting || !d.id || isActive(d);
  return el("span", { class: "doc" + (on ? "" : " off") },
    el("button", { type: "button", textContent: d.name + (on ? "" : "（不再送出）"), title: "看內容", onclick: () => showDoc(d) }),
    waiting ? el("button", { type: "button", class: "x", textContent: "×", "aria-label": `移除 ${d.name}`, onclick: () => dropDoc(d) }) : null);
}
const renderDocs = () => $("docChips").replaceChildren(...S.docs.map(docChip));
const showDoc = guard(async (d) => {
  const text = d.text ?? (await api("/api/doc?id=" + encodeURIComponent(d.id))).text;
  const on = isPending(d) || isActive(d);
  const note = !d.id && !isPending(d) ? "正在送出。" : isPending(d) ? "還沒送出。按「送出」後會留在這個對話，之後每一句都會一起送出。" : on ? "目前每一句都會一起送出。" : "已經不再送出。需要時可以重新附上。";
  const answer = await dialog(d.name, [el("p", { class: "note", textContent: note }), el("pre", { textContent: text, tabIndex: 0 })],
    [["關閉", ""], on ? ["不再送出", "drop"] : d.id ? ["附到下一句", "again", "primary"] : null].filter(Boolean), { head: [sizeButtons()] });
  if (answer === "drop") return dropDoc(d);
  if (answer !== "again") return;
  if (S.docs.length >= MAX_DOCS) return toast(`一次最多附 ${MAX_DOCS} 份文件。`);
  if (!S.docs.some((x) => x.id === d.id)) S.docs.push({ id: d.id, name: d.name });
  renderDocs();
  renderUsage();
  $("input").focus();
});

// ------------------------------------------------------------ 附圖
const imageUrl = (p) => p.url || "/api/image?id=" + p.id;
const writes = () => !!(S.settings.handoff && $("input").value.trim()); // 沒寫需求就只看圖
const lookGuides = () => S.items.filter((i) => i.tags.includes(LOOK_TAG) && i.type !== "hidden" && i.pickable);
/** 沒有手動選過時，主技能本身就是看圖指引的話直接用它。 */
function currentGuide() {
  const ids = lookGuides().map((i) => i.id), want = S.guide ?? selection().main;
  return ids.includes(want) ? want : "";
}
const lookOptions = () => (S.images.length ? { guide: currentGuide(), handoff: !!S.settings.handoff } : clipReady() ? { handoff: !!S.settings.handoff } : {});

function thumb(p, n, onclick, label = `看圖${n + 1}`) {
  return el("button", { type: "button", class: "thumb", title: label, "aria-label": label, onclick }, el("img", { src: imageUrl(p), alt: "" }), el("b", { textContent: `圖${n + 1}` }));
}
const showImage = guard(async (p, title = "附圖", file = "附圖") => {
  const save = el("a", { class: "button first", href: imageUrl(p), download: file.replace(/[<>:"/\\|?*]+/g, " ") + ".jpg", textContent: "下載圖片" });
  const again = await dialog(title, el("img", { src: imageUrl(p), alt: title }), [["關閉", ""], [title === "附圖" ? "再附到下一句" : "附到下一句", "again", "primary"]], { tools: [save] });
  if (again === "again") useImage(p);
});
function useImage(p) {
  if (S.video) return toast(ONE_KIND);
  if (S.images.length >= MAX_IMAGES) return toast(`一次最多附 ${MAX_IMAGES} 張圖片。`);
  if (!S.images.some((x) => x.id && x.id === p.id)) S.images.push({ id: p.id, w: p.w, h: p.h });
  renderLook();
  renderUsage();
  $("input").focus();
}
/** 沒變就不重畫，避免打開的選單被定期更新關掉。 */
function fillSelect(id, rows, value) {
  const listing = JSON.stringify(rows);
  if ($(id).dataset.listing !== listing) {
    $(id).dataset.listing = listing;
    $(id).replaceChildren(...rows.map(([v, label, title]) => el("option", { value: v, textContent: label, title })));
  }
  $(id).value = value;
}
function renderLook() {
  $("attached").hidden = !S.images.length && !S.video;
  $("guideLabel").hidden = !!S.video;
  renderClip();
  $("thumbs").replaceChildren(...S.images.map((p, n) => thumb(p, n, () => { S.images.splice(n, 1); renderLook(); renderUsage(); }, `移除圖${n + 1}`)));
  const eyes = S.models.models.filter((m) => m.vision);
  fillSelect("visionModel", eyes.length ? eyes.map((m) => [m.name, `${shortName(m.name)}（${gb(m.size)}）`, m.name]) : [["", "沒有看得懂圖的模型", ""]], eyes.length ? S.settings.vision_model : "");
  fillSelect("guide", [["", "一般描述", ""], ...lookGuides().map((i) => [i.id, i.title, i.id])], currentGuide());
  $("handoff").checked = !!S.settings.handoff;
}
/** 縮小並轉成 JPEG。順便去掉照片裡的拍攝地點等資訊。 */
async function shrink(file) {
  let bitmap;
  try { bitmap = await createImageBitmap(file); } catch { throw new Error(`瀏覽器讀不懂這個檔案：${file.name || "圖片"}。請改用 JPG、PNG 或 WebP。`); }
  const scale = Math.min(1, Math.sqrt(MAX_PIXELS / (bitmap.width * bitmap.height)));
  const w = Math.max(32, Math.round(bitmap.width * scale)), h = Math.max(32, Math.round(bitmap.height * scale));
  const canvas = el("canvas", { width: w, height: h }), pen = canvas.getContext("2d");
  pen.fillStyle = "#fff"; // JPEG 沒有透明
  pen.fillRect(0, 0, w, h);
  pen.imageSmoothingQuality = "high";
  pen.drawImage(bitmap, 0, 0, w, h);
  bitmap.close();
  return { url: canvas.toDataURL("image/jpeg", 0.92), w, h };
}
const addImages = guard(async (files) => {
  const list = [...files].filter((f) => f.type.startsWith("image/"));
  if (!list.length) return toast("這裡只能附圖片。");
  if (S.video) return toast(ONE_KIND);
  const conv = S.conv?.id;
  for (const f of list) {
    if (S.images.length >= MAX_IMAGES) { toast(`一次最多附 ${MAX_IMAGES} 張圖片。`); break; }
    let p;
    try { p = await shrink(f); } catch (e) { toast(e.message); continue; } // 一張壞掉不影響其他張
    if (S.conv?.id !== conv) return; // 處理期間換了對話
    S.images.push(p);
    renderLook();
  }
  renderUsage();
  $("input").focus();
});
/** 送出時才存檔，貼了又移除的圖片不會留在硬碟。 */
async function upload(images) {
  for (const p of images) if (!p.id) Object.assign(p, await api("/api/image", { data: p.url.split(",")[1] }));
  return images.map((p) => p.id);
}

// ------------------------------------------------------------ 附影片
const VIDEO_TYPES = "mp4 m4v mov webm mkv avi wmv flv mpg mpeg mts m2ts ogv 3gp".split(" "), MAX_VIDEO_BYTES = 2e9;
const ONE_KIND = "影片和圖片請分開送出。可以先送影片，看完再附圖。";
const extension = (name) => name.split(".").pop().toLowerCase();
const isVideo = (f) => VIDEO_TYPES.includes(extension(f.name)) || (f.type.startsWith("video/") && !DOC_TYPES.includes(extension(f.name)));
const clipReady = () => (S.video?.shots ? S.video : null);
const clipBody = (v) => v && { id: v.id, name: v.name, length: v.length, shots: v.shots.map(({ label, start, end, move, frames }) => ({ label, start, end, move, frames: frames.map(({ id, t }) => ({ id, t })) })) };
/** 一分鐘內寫秒數，更長就寫成 1:05.0。 */
const timeText = (t) => (t < 60 ? `${t.toFixed(1)} 秒` : `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`);
const readClock = (text) => text.trim().split(/[:：]/).reduce((sum, part) => sum * 60 + Number(part), 0);
const spanText = (s) => (s.end < 60 ? `${s.start.toFixed(1)}–${s.end.toFixed(1)} 秒` : `${timeText(s.start)}–${timeText(s.end)}`);

/** 取消處理，並請程式刪掉暫存影片。 */
function dropClip() {
  const v = S.video;
  S.video = null;
  v?.abort?.abort();
  if (v?.id) api("/api/video/drop", { id: v.id }).catch(() => {});
}
/** 處理影片期間的共同外框：顯示等待時間，失敗就還原。 */
async function working(what, before, job) {
  const mine = S.video, began = Date.now();
  const tick = () => { mine.wait = `${what}…已等 ${Math.round((Date.now() - began) / 1000)} 秒`; if ($("clipWait")) $("clipWait").textContent = mine.wait; };
  tick();
  renderLook();
  const timer = setInterval(tick, 1000);
  try {
    const done = await job();
    if (S.video === mine) S.video = done;
  } catch (e) {
    if (S.video !== mine) return; // 使用者自己取消的
    S.video = before;
    toast(e.message);
  } finally {
    clearInterval(timer);
    renderLook();
    renderUsage();
  }
}
const addVideo = guard(async (file) => {
  if (S.images.length) return toast(ONE_KIND);
  if (!file.size) return toast(`「${file.name}」是空的。`);
  if (file.size > MAX_VIDEO_BYTES) return toast(`「${file.name}」太大（上限 2 GB）。請先剪短。`);
  dropClip();
  const id = [...crypto.getRandomValues(new Uint8Array(12))].map((n) => n.toString(16).padStart(2, "0")).join(""), abort = new AbortController();
  S.video = { id, name: file.name, abort };
  await working("正在找鏡頭和截圖", null, async () => {
    let res;
    try {
      res = await fetch(`/api/video?id=${id}&name=${encodeURIComponent(file.name)}`, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file, signal: abort.signal });
    } catch { throw new Error("影片沒有傳完。請確認檔案沒有被移動，而且啟動 PromptDesk 的視窗還開著。"); }
    const data = await res.json();
    if (!res.ok) throw new Error(data.error);
    return data;
  });
  $("input").focus();
});
const recut = guard(async (from, to) => {
  const v = S.video, start = readClock(from), end = readClock(to);
  if (!(start >= 0 && end > start)) return toast("時間不正確。可以填秒數（75）或分秒（1:15），結束要比開始晚。");
  S.video = { id: v.id, name: v.name };
  await working("正在重新截圖", v, async () => ({ ...v, ...(await api("/api/video/range", { id: v.id, start, end })) }));
});
function renderClip() {
  const v = S.video, box = $("clip");
  box.hidden = !v;
  if (!v) return box.replaceChildren();
  const away = el("button", { type: "button", class: "quiet", textContent: v.shots ? "移除影片" : "取消", onclick: () => { dropClip(); renderLook(); renderUsage(); } });
  const head = el("div", { class: "row head" }, el("span", { class: "title", textContent: v.name }), away);
  if (!v.shots) return box.replaceChildren(head, el("p", { class: "note", id: "clipWait", role: "status", textContent: v.wait || "" }));
  const count = v.shots.reduce((n, s) => n + s.frames.length, 0);
  const from = el("input", { type: "text", value: timeText(v.start ?? 0).replace(" 秒", ""), "aria-label": "從" }), to = el("input", { type: "text", value: timeText(v.end ?? v.length).replace(" 秒", ""), "aria-label": "到" });
  const go = () => recut(from.value, to.value);
  for (const i of [from, to]) i.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); if (!e.isComposing) go(); } };
  box.replaceChildren(head,
    el("p", { class: "note", textContent: `全長 ${timeText(v.length)}，找到 ${v.shots.length} 段、${count} 張截圖。看完大約要 ${minutes(v.shots.length * 6000)}，另加載入模型的時間。`
      + (v.more ? `影片較長，目前只截到 ${timeText(v.end)}。要看後面，請改下面的時間。` : "") }),
    el("div", { class: "cuts" }, v.shots.map((s) => {
      const mid = s.frames[s.frames.length >> 1];
      return el("div", { class: "cut" },
        el("button", { type: "button", class: "pic", title: "放大", "aria-label": `放大${s.label}`, onclick: () => showFrames(s) }, el("img", { src: imageUrl(mid), alt: "" })),
        v.shots.length > 1 ? el("button", { type: "button", class: "x", textContent: "×", title: "不看這一段", "aria-label": `不看${s.label}`, onclick: () => { v.shots = v.shots.filter((x) => x !== s); renderClip(); renderUsage(); } }) : null,
        el("span", { textContent: `${s.label}　${spanText(s)}` }), s.move ? el("small", { textContent: s.move }) : null);
    })),
    v.id ? el("div", { class: "row span" }, "從", from, "到", to, el("button", { type: "button", textContent: "只看這段時間", onclick: go })) : "");
}
/** 送出前放大看，還不能附到下一句。 */
const showFrames = (s) => dialog(`${s.label}　${spanText(s)}`, s.frames.map((f) => el("div", {}, el("p", { class: "note", textContent: timeText(f.t) }), el("img", { src: imageUrl(f), alt: `${timeText(f.t)}的截圖` }))), [["關閉", ""]]);
/** 對話裡的一個鏡頭。看完之前先放中間那張。 */
function shotCard(v, s) {
  const at = s.key ?? s.frames.length >> 1, best = s.frames[at];
  const open = (f) => showImage(f, `${s.label}　${timeText(f.t)}`, `${v.name.replace(/\.[^.]+$/, "")} ${s.label} ${f.t.toFixed(1)}秒`);
  const lines = (s.text || "").split("\n").filter((x) => x.trim());
  return el("section", { class: "shot" },
    el("div", {}, el("button", { type: "button", class: "pic", title: "放大或下載", "aria-label": `${s.label}的代表畫面`, onclick: () => open(best) }, el("img", { src: imageUrl(best), alt: "" })),
      el("div", { class: "strip" }, s.frames.map((f, n) => el("button", { type: "button", class: "thumb", title: timeText(f.t), "aria-label": `${timeText(f.t)}的截圖`, "aria-pressed": String(n === at), onclick: () => open(f) }, el("img", { src: imageUrl(f), alt: "" }))))),
    el("div", {}, el("h4", {}, s.label, el("span", { textContent: spanText(s) })),
      s.move ? el("p", {}, el("strong", { textContent: "運鏡：" }), s.move) : null,
      lines.map((x) => { const m = x.match(/^([^：:]{1,6})[：:](.*)$/); return el("p", {}, m ? [el("strong", { textContent: m[1] + "：" }), ...inline(m[2])] : inline(x)); }),
      lines.length ? null : el("p", { class: "status", textContent: s.text === "" ? "模型沒有寫出說明。" : v.live ? "正在看…" : "還沒看到這一段。" }),
      el("button", { type: "button", class: "quiet", textContent: `把 ${timeText(best.t)}的截圖附到下一句`, onclick: () => useImage(best) })));
}
addEventListener("pagehide", () => { if (S.video?.id) navigator.sendBeacon("/api/video/drop", new Blob([JSON.stringify({ id: S.video.id })], { type: "application/json" })); });

function renderBusy() {
  $("send").hidden = S.busy;
  $("stop").hidden = !S.busy;
  for (const id of ["undo", "conv", "newConv", "exportConv", "importConv", "rename", "removeConv", "makeCard", "carry", "uncover", "suggest", "model", "ctx", "think", "unload", "visionModel", "guide", "handoff"]) $(id).disabled = S.busy;
  if (!S.busy) { $("undo").disabled = !S.conv?.messages.length; $("unload").disabled = !S.models.loaded.length; }
}
function renderAll() {
  renderTop(); renderLeft(); renderConvs(); renderLog(); renderLook(); renderDocs(); renderOnce(); renderCard(); renderBusy(); renderUsage();
}
function busy(on, key = "") { S.busy = on; S.busyKey = key; renderBusy(); if (!on) renderUsage(); }

async function send() {
  const text = $("input").value.trim();
  if ((!text && !S.images.length && !S.docs.length && !S.video) || S.busy || !S.conv) return;
  if (S.video && !clipReady()) return toast("影片還在處理，請等截圖出現再送出。");
  busy(true, S.conv.id); // 上傳圖片期間也不能重複送出
  const images = S.images, options = lookOptions(), docs = S.docs, video = S.video;
  let ids;
  try { await saveCard(); ids = await upload(images); } catch (e) { busy(false); throw e; }
  const id = S.conv.id, once = [...S.once], before = S.conv.messages.length;
  const live = el("div", { class: "msg" });
  const loaded = (model) => S.models.loaded.some((m) => m.name === model);
  let waiting = loaded(S.settings.model) ? "模型正在讀內容" : "正在載入模型並讀內容，第一次可能要幾分鐘";
  const status = el("p", { class: "status", textContent: waiting + "…" });
  let began = Date.now();
  const clock = setInterval(() => (status.textContent = `${waiting}…已等 ${Math.round((Date.now() - began) / 1000)} 秒`), 1000);
  const thinkBox = el("div"), think = el("details", { class: "think", hidden: true }, el("summary", { textContent: "正在思考…" }), thinkBox);
  const body = el("div"), seenBody = el("div");
  const seen = el("details", { class: "seen", hidden: true, open: true }, el("summary", { textContent: "圖片分析" }), seenBody);
  const film = video && { ...video, live: true, shots: video.shots.map((s) => ({ ...s })) };
  if (film) seen.replaceChildren(el("summary", { textContent: `影片分析，${film.shots.length} 段` }));
  // 輪到哪一段才顯示哪一段，畫面才跟得上。第 0 個是標題
  const card = (n) => { const old = seen.children[n], fresh = shotCard(film, film.shots[n - 1]); if (old) old.replaceWith(fresh); else seen.append(fresh); };
  let shotAt = 0, firstShot = 0;
  live.append(seen, status, think, body);
  if (!before) $("log").replaceChildren();
  $("input").value = "";
  S.once = [];
  S.images = [];
  S.docs = []; // 要在畫出訊息之前清掉，附件才不會被當成還沒送出
  S.video = null;
  $("log").append(messageNode({ role: "user", text, once, images, docs, video }), live);
  S.pinned = true;
  renderDocs();
  renderOnce();
  renderLook();
  scrollDown();
  let answer = "", analysis = "", queued = false, failed = null;
  const paint = () => { queued = false; if (!film) seenBody.replaceChildren(...markdown(analysis)); else if (shotAt) card(shotAt); body.replaceChildren(...markdown(answer)); scrollDown(); };
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(paint); } };
  try {
    for await (const row of stream("/api/chat", { id, text, once, images: ids, docs: docs.map(({ id, name, text }) => (text ? { name, text } : { id, name })), video: clipBody(video), ...options })) {
      if (row.t === "think") { status.hidden = true; think.hidden = false; thinkBox.append(row.text); scrollDown(); }
      else if (row.t === "stage") {
        const same = S.settings.model === S.settings.vision_model;
        waiting = row.stage === "look"
          ? `${shortName(row.model)} ${loaded(row.model) ? "正在看圖" : "正在載入並看圖，通常不到一分鐘"}`
          : `看完了，${same ? "" : "換成 "}${shortName(row.model)}${same ? " 接著寫" : "，載入可能要一到幾分鐘"}`;
        if (row.of) { // 影片：一次看一個鏡頭
          seen.hidden = false;
          shotAt = row.n;
          card(shotAt);
          if (row.n === 2) firstShot = Date.now(); // 第一個鏡頭含載入時間，不能拿來推算
          const left = row.n > 2 ? ((Date.now() - firstShot) / (row.n - 2)) * (row.of - row.n + 1) : 0;
          waiting = row.n === 1 ? waiting.replace("看圖", "看影片截圖") : `正在看第 ${row.n} 段，共 ${row.of} 段${left > 5000 ? `，大約還要 ${minutes(left)}` : ""}`;
        }
        began = Date.now();
        status.textContent = waiting + "…";
        status.hidden = false;
        scrollDown();
      }
      else if (row.t === "watch") { const s = film.shots[shotAt - 1]; s.text = (s.text || "") + row.text; later(); }
      else if (row.t === "shot") { Object.assign(film.shots[row.n - 1], { text: row.text, key: row.key }); card(row.n); shotAt = 0; scrollDown(); }
      else if (row.t === "seen") { status.hidden = true; seen.hidden = false; analysis += row.text; later(); }
      else if (row.t === "delta") { status.hidden = true; answer += row.text; later(); }
      else if (row.t === "empty") failed = new Error(row.message);
    }
  } catch (e) { failed = e; }
  clearInterval(clock);
  try {
    S.conv = await api("/api/conv?id=" + encodeURIComponent(id));
    if (failed) {
      toast(failed.message);
      // 沒有存進對話就把文字還給使用者，不用重打
      if (S.conv.messages.length === before && !$("input").value) { $("input").value = text; S.once = once; S.images = [...images, ...S.images].slice(0, MAX_IMAGES); S.docs = [...docs, ...S.docs].slice(0, MAX_DOCS); if (video && !S.video) S.video = video; }
    }
    takeState(await api("/api/state"));
    S.models = await api("/api/models");
  } catch (e) {
    toast(e.message);
    if (!$("input").value) $("input").value = text;
  }
  busy(false);
  renderAll();
}

const saveCard = guard(async () => {
  if (!S.conv || $("card").value === S.conv.card) return;
  S.conv = await api("/api/conv/edit", { id: S.conv.id, card: $("card").value });
  renderCard();
  renderUsage();
});

const makeCard = guard(async () => {
  if (S.busy || !S.conv) return;
  await saveCard();
  const id = S.conv.id;
  const area = el("textarea", { readOnly: true, "aria-label": "交接卡草稿" });
  const note = el("p", { class: "note", textContent: "模型正在整理。完成後可以修改，按「套用」才會生效。" });
  let result = null;
  const closed = dialog("整理交接卡", [note, area], [["取消", ""], ["套用", "yes", "primary"]]);
  const apply = $("dialogActions").lastChild;
  apply.disabled = true;
  busy(true, id);
  const work = (async () => {
    try {
      for await (const row of stream("/api/card", { id })) {
        if (row.t === "stage") { area.value = ""; if (row.of > 1) note.textContent = `對話較長，分批整理：第 ${row.n} 批，共 ${row.of} 批。`; }
        else if (row.t === "delta") { area.value += row.text; area.scrollTop = area.scrollHeight; }
        else if (row.t === "done") {
          result = row;
          area.value = row.card;
          area.readOnly = false;
          area.scrollTop = 0;
          apply.disabled = false;
          note.textContent = "請檢查有沒有漏掉或寫錯，可以直接修改。套用後，舊對話不再送出，但原文仍會保留。";
        }
      }
    } catch (e) { note.textContent = e.message; }
    busy(false);
  })();
  const answer = await closed;
  if (!result && S.busy) await api("/api/stop", { id });
  await work;
  if (answer !== "yes" || !result) return;
  S.conv = await api("/api/conv/edit", { id, card: area.value, card_upto: result.upto });
  $("card").value = S.conv.card;
  renderAll();
});

// ------------------------------------------------------------ @ 選單
let mention = null;
function updateMention() {
  const box = $("input"), before = box.value.slice(0, box.selectionStart);
  const m = before.match(/(^|[\s，。、：；（])@([^\s@]*)$/);
  mention = null;
  if (m) {
    const q = m[2].toLowerCase();
    const list = S.items.filter((i) => i.type !== "hidden" && i.pickable && !S.once.includes(i.id) && `${i.title} ${i.id} ${i.tags.join(" ")}`.toLowerCase().includes(q)).slice(0, 12);
    if (list.length) mention = { list, at: 0, start: box.selectionStart - m[2].length - 1, end: box.selectionStart };
  }
  renderMention();
}
function renderMention() {
  $("mention").hidden = !mention;
  if (!mention) return;
  $("mention").replaceChildren(...mention.list.map((i, n) => el("li", {
    role: "option", "aria-selected": String(n === mention.at), onmousedown: (e) => { e.preventDefault(); takeMention(n); },
  }, el("span", { textContent: `${i.title}　` }, el("span", { class: "num", textContent: (i.skill_dir || i.folder) + (i.variants.length ? `　${i.lang}` : "") })), el("span", { class: "num", textContent: num(i.tokens) }))));
  $("mention").children[mention.at].scrollIntoView({ block: "nearest" });
}
function takeMention(n) {
  const box = $("input"), { list, start, end } = mention;
  S.once.push(list[n].id);
  box.setRangeText("", start, end, "end");
  mention = null;
  renderMention();
  renderOnce();
  renderUsage();
  box.focus();
}

// ------------------------------------------------------------ 事件
$("composer").addEventListener("submit", (e) => { e.preventDefault(); if (!$("send").disabled) guard(send)(); });
$("input").addEventListener("input", () => { updateMention(); renderUsage(); });
$("input").addEventListener("blur", () => { mention = null; renderMention(); });
$("input").addEventListener("keydown", (e) => {
  if (e.isComposing || e.keyCode === 229) return; // 中文輸入法選字中
  if (mention) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (step) { e.preventDefault(); mention.at = (mention.at + step + mention.list.length) % mention.list.length; return renderMention(); }
    if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); return takeMention(mention.at); }
    if (e.key === "Escape") { mention = null; return renderMention(); }
  }
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("composer").requestSubmit(); }
});
$("log").addEventListener("scroll", () => { const l = $("log"); S.pinned = l.scrollHeight - l.scrollTop - l.clientHeight < 60; });
$("stop").onclick = guard(() => api("/api/stop", { id: S.busyKey }));
$("undo").onclick = guard(async () => {
  const r = await api("/api/conv/undo", { id: S.conv.id });
  S.conv = r.conv;
  $("input").value = r.text;
  S.once = r.once.filter((o) => S.byId.has(fileOf(o)));
  S.images = r.images;
  dropClip();
  S.video = r.video;
  S.docs = r.docs.map(({ id, name }) => ({ id, name }));
  await refresh();
  $("input").focus();
});
$("attach").onclick = () => $("filePick").click();
$("filePick").onchange = (e) => { const files = [...e.target.files]; e.target.value = ""; if (files.length) addFiles(files); };
$("docPick").accept = DOC_TYPES.map((t) => "." + t).join(",");
$("attachDoc").onclick = () => $("docPick").click();
$("docPick").onchange = $("filePick").onchange;
$("videoPick").accept = "video/*," + VIDEO_TYPES.map((t) => "." + t).join(",");
$("attachVideo").onclick = () => $("videoPick").click();
$("videoPick").onchange = $("filePick").onchange;
document.addEventListener("paste", (e) => {
  const files = [...e.clipboardData.files];
  // 從 Word 之類複製時會同時帶文字和圖片，這時以文字為準
  if (!files.length || e.clipboardData.getData("text/plain") || $("dialog").open) return;
  e.preventDefault();
  addFiles(files);
});
const talk = document.querySelector(".talk");
const carriesFiles = (e) => e.dataTransfer?.types.includes("Files");
// 整個頁面都攔下來，否則拖到旁邊時瀏覽器會直接打開檔案、離開這一頁
document.addEventListener("dragover", (e) => { if (carriesFiles(e)) { e.preventDefault(); talk.classList.toggle("drop", !$("dialog").open); } });
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) talk.classList.remove("drop"); });
document.addEventListener("drop", (e) => {
  talk.classList.remove("drop");
  if (!carriesFiles(e)) return;
  e.preventDefault();
  if (!$("dialog").open) addFiles(e.dataTransfer.files);
});
$("visionModel").onchange = guard(async (e) => { takeState(await api("/api/settings", { vision_model: e.target.value })); renderTop(); renderUsage(); });
$("handoff").onchange = guard(async (e) => { takeState(await api("/api/settings", { handoff: e.target.checked })); renderUsage(); });
$("guide").onchange = (e) => { S.guide = e.target.value; renderUsage(); };
$("theme").onchange = (e) => { layout.theme = e.target.value; applyLayout(); saveLayout(); };
$("search").oninput = typed;
$("rescan").onclick = guard(async () => { takeState(await api("/api/rescan", {})); renderAll(); if (S.type === "database") await lookUp(); toast(`掃描完成，共 ${S.items.length} 份檔案。`); });
$("model").onchange = guard(async (e) => { takeState(await api("/api/settings", { model: e.target.value })); renderTop(); renderUsage(); });
$("ctx").onchange = guard(async (e) => { takeState(await api("/api/settings", { num_ctx: +e.target.value })); renderTop(); renderUsage(); });
$("think").onchange = guard(async (e) => { takeState(await api("/api/settings", { think: e.target.checked })); });
$("unload").onclick = guard(async () => {
  for (const m of S.models.loaded) await api("/api/unload", { model: m.name });
  // Ollama 需要一點時間才真的釋放
  for (let i = 0; i < 10 && S.models.loaded.length; i++) { await new Promise((r) => setTimeout(r, 500)); await loadModels(); }
  toast(S.models.loaded.length ? "Ollama 還在釋放，請稍後再看。" : "模型已釋放。下次對話會重新載入。");
});
$("conv").onchange = guard(async (e) => { const id = e.target.value; await saveCard(); await openConv(id); });
$("newConv").onclick = guard(async () => {
  await saveCard();
  const keep = selection();
  await newConv();
  if (keep.main || keep.refs.length) await select(keep); // 沿用目前的檔案
});
$("exportConv").onclick = guard(async () => {
  await saveCard();
  const r = await reach("/api/export?id=" + encodeURIComponent(S.conv.id));
  const file = await r.blob(), url = URL.createObjectURL(file);
  const name = decodeURIComponent(r.headers.get("Content-Disposition").split("UTF-8''")[1]);
  el("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
  toast(`已匯出「${name}」（${file.size < 1e6 ? Math.ceil(file.size / 1e3) + " KB" : (file.size / 1e6).toFixed(1) + " MB"}），在瀏覽器的下載資料夾。`);
});
$("importConv").onclick = () => $("importFile").click();
$("importFile").onchange = guard(async (e) => {
  const file = e.target.files[0];
  e.target.value = ""; // 同一個檔案可以再選一次
  if (!file) return;
  await saveCard();
  busy(true, "import");
  let r;
  try {
    r = await (await reach("/api/import", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file })).json();
  } finally { busy(false); }
  await refresh();
  await openConv(r.conv.id);
  const lost = [r.images && `${r.images} 張圖片`, r.docs && `${r.docs} 份附件`].filter(Boolean).join("、");
  if (!lost && !r.missing.length) return toast(`已匯入「${r.conv.title}」。`);
  await dialog(`已匯入「${r.conv.title}」`, [
    lost ? el("p", { textContent: `匯出檔裡沒有或讀不到 ${lost}，已經略過。對話文字都在。` }) : null,
    r.missing.length ? el("p", { textContent: "這台電腦找不到下面的檔案，要補上或改選其他檔案才能繼續對話：" }) : null,
    r.missing.length ? el("ul", {}, r.missing.map((x) => el("li", { textContent: x }))) : null,
  ].filter(Boolean), [["知道了", "", "primary"]]);
});
$("rename").onclick = guard(async () => {
  const title = await askText("對話改名", "名稱", S.conv.title);
  if (!title) return;
  S.conv = await api("/api/conv/edit", { id: S.conv.id, title });
  await refresh();
});
$("removeConv").onclick = guard(async () => {
  if (!(await confirmBox("刪除對話", `要刪除「${S.conv.title}」嗎？檔案會移到 data/deleted，需要時可以手動搬回來。`, "刪除"))) return;
  takeState(await api("/api/conv/delete", { id: S.conv.id }));
  if (S.conversations.length) await openConv(S.conversations[0].id); else await newConv();
});
$("saveSet").onclick = guard(async () => {
  const now = selection();
  if (!now.main && !now.refs.length) return toast("請先在左邊選主技能或參考文件。");
  const name = await askText("存成組合", "組合名稱（同名會覆蓋）", S.sets.find(sameSet)?.name || "");
  if (!name) return;
  if (S.sets.some((s) => s.name === name && !sameSet(s)) && !(await confirmBox("覆蓋組合", `已經有「${name}」，要用目前的選擇覆蓋嗎？`, "覆蓋"))) return;
  takeState(await api("/api/sets/save", { name, ...now }));
  renderLeft();
});
$("clearSel").onclick = () => select({ main: null, refs: [] });
$("preview").onclick = guard(async () => {
  const u = await api("/api/assemble", { ...draftBody(), full: true });
  const who = { system: "系統（規則、技能、參考、附件、交接卡）", user: "使用者", assistant: "助手" };
  const looking = (S.images.length || clipReady()) && !writes();
  await dialog(looking ? (S.images.length ? "實際送給看圖模型的內容（另附圖片）" : "實際送給看圖模型的內容（每個鏡頭一次，另附截圖）") : "實際送給 Ollama 的內容", u.messages.map((m) => el("div", {}, el("p", { class: "note", textContent: who[m.role] }), el("pre", { textContent: m.content, tabIndex: 0 }))), [["關閉", ""]]);
});
$("suggest").onclick = guard(async () => {
  const text = $("input").value.trim() || S.conv?.messages.filter((m) => m.role === "user").at(-1)?.text || "";
  if (!text) { $("input").focus(); return toast("請先在輸入框寫下需求，再按「幫我挑」。"); }
  $("suggest").textContent = "挑選中…";
  busy(true, "suggest");
  let r;
  try { r = await api("/api/suggest", { text }); } finally { $("suggest").textContent = "幫我挑"; busy(false); }
  if (!(await confirmBox(`建議：${r.name}`, r.reason || "模型沒有說明理由。", "套用"))) return;
  if (r.kind === "set") { const s = S.sets.find((x) => x.name === r.name); await select({ main: s.main, refs: s.refs }); }
  else await select({ main: r.id, refs: [] });
});
$("card").onblur = saveCard;
$("makeCard").onclick = makeCard;
$("carry").onclick = guard(async () => { await saveCard(); await newConv(S.conv.id); toast("已開新對話，沿用同樣的檔案、附件和交接卡。"); });
$("uncover").onclick = guard(async () => { S.conv = await api("/api/conv/edit", { id: S.conv.id, card_upto: 0 }); renderAll(); });
for (const [button, panel] of [["toggleLeft", "left"], ["toggleRight", "right"]]) $(button).onclick = () => {
  const other = panel === "left" ? "right" : "left";
  $(other).classList.remove("open");
  const open = $(panel).classList.toggle("open");
  $(button).setAttribute("aria-expanded", String(open));
};
document.querySelector(".talk").addEventListener("click", () => { $("left").classList.remove("open"); $("right").classList.remove("open"); });

setupGrip("gripLeft", "left");
setupGrip("gripRight", "right");
applyLayout();
addEventListener("resize", applyLayout);

(async () => {
  try {
    takeState(await api("/api/state"));
    const last = localStorage.getItem("conv");
    const pick = S.conversations.find((c) => c.id === last) || S.conversations[0];
    if (pick) await openConv(pick.id); else await newConv();
    await loadModels();
    renderBusy();
  } catch (e) { toast(e.message); }
  // 定期更新顯示卡狀態，讓警告跟得上 ComfyUI 的使用情形
  setInterval(() => { if (!document.hidden && !S.busy) loadModels().catch(() => {}); }, 15000);
})();
