"use strict";
document.querySelector("#login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = document.querySelector("#error");
  try {
    const response = await fetch("/login", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({password: event.currentTarget.elements.password.value})
    });
    if (response.ok) return location.reload();
    error.textContent = (await response.json()).detail;
  } catch {
    error.textContent = "Dashboard is unavailable";
  }
});
