document.getElementById("send-test").addEventListener("click", async () => {
  const btn = document.getElementById("send-test");
  btn.disabled = true;
  const originalText = btn.innerHTML;
  btn.textContent = "Sending...";
  try {
    const res = await fetch("/settings/email/test", { method: "POST" });
    const data = await res.json();
    showToast(data.message, data.ok ? "success" : "error");
  } catch (e) {
    showToast("Failed to send test email: " + e, "error");
  } finally {
    btn.disabled = false;
    btn.innerHTML = originalText;
  }
});
