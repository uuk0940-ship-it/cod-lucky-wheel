const spinBtn = document.getElementById("spinBtn");
if (spinBtn) {
  spinBtn.addEventListener("click", async () => {
    const resultBox = document.getElementById("spinResult");
    const wheel = document.getElementById("wheel");
    spinBtn.disabled = true;
    spinBtn.textContent = "در حال چرخش...";
    resultBox.textContent = "";
    try {
      const form = document.getElementById("spinForm");
      const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.message || "خطا در ثبت نتیجه");
      wheel.classList.add("spinning");
      wheel.style.transform = `rotate(${1440 + Math.floor(Math.random()*360)}deg)`;
      setTimeout(() => {
        resultBox.innerHTML = `<div class="result-card"><span class="result-label">نتیجه نهایی · چرخش شماره ${data.spin_number}</span><strong></strong><p></p></div>`;
        resultBox.querySelector("strong").textContent = data.prize;
        resultBox.querySelector("p").textContent = data.empty
          ? "این بار پوچ شد! نتیجه در سرور ثبت شده است."
          : "تبریک! نتیجه در سرور ثبت شده است.";
        spinBtn.remove();
      }, 3300);
    } catch (err) {
      resultBox.textContent = err.message;
      spinBtn.disabled = false;
      spinBtn.textContent = "تلاش دوباره";
    }
  });
}
