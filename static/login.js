"use strict";

const form = document.querySelector("#login");
const password = form.elements.password;
const visibility = document.querySelector("#show-password");
visibility.addEventListener("click", () => {
  const show = password.type === "password";
  password.type = show ? "text" : "password";
  visibility.textContent = show ? "Hide password" : "Show password";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = document.querySelector("#error");
  const submit = form.querySelector("[type=submit]");
  error.textContent = "";
  submit.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({username: form.elements.username.value, password: password.value,
        remember: form.elements.remember.checked})
    });
    if (response.ok) return location.assign("/");
    error.textContent = response.status === 429 ? "Too many login attempts. Try again in one minute." :
      response.status === 401 ? "Incorrect username or password." : "Could not log in. Please try again.";
  } catch {
    error.textContent = "Could not reach Daikin Manager.";
  } finally {
    submit.disabled = false;
  }
});
