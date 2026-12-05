// 演示：红卡片批准 → 「执行完了」；三种搭法切换
const COMBOS = {
  one: { who: ["主号 · 本机", "root 执行器 · 本机"], text: "最简单的一套：一个号干全套。要 root 就出红卡片，你批准后本机执行。界面里不出现交接。" },
  codex: { who: ["主号 · 本机", "Codex · 另一台机器", "root 执行器 × 2"], text: "号写代码、查问题；Codex 当另一双手，去另一台机器干活或给第二意见。交接都要你点头。" },
  two: { who: ["号 A · 本机", "号 B · 本机或别处"], text: "额度分摊（一个用完换另一个接着做），或者一个写一个审。同一台机器装起来跟一个号一样简单。" },
};
const combo = document.getElementById("combo");
function show(key) {
  const c = COMBOS[key];
  combo.innerHTML = '<div class="who">' + c.who.map((w) => '<span class="chip">' + w + "</span>").join("") + "</div><p>" + c.text + "</p>";
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.combo === key));
}
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => show(b.dataset.combo)));
show("one");

const st = document.getElementById("rcSt");
function decide(ok) {
  document.querySelector(".rc-act").hidden = true;
  st.hidden = false;
  if (!ok) { st.textContent = "你没批准，没执行"; return; }
  st.textContent = "已批准，等执行器来领…";
  setTimeout(() => { st.textContent = "正在本机以 root 执行…"; }, 700);
  setTimeout(() => { st.textContent = "✓ 执行完了：Valid configuration · reload ok"; st.classList.add("done"); }, 1600);
}
document.getElementById("approve").addEventListener("click", () => decide(true));
document.getElementById("reject").addEventListener("click", () => decide(false));
