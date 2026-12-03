"use strict";

const form = document.querySelector("#login");
const password = form.elements.password;
const visibility = document.querySelector("#show-password");
visibility.addEventListener("click", () => {
  const show = password.type === "password";
  password.type = show ? "text" : "password";
  visibility.textContent = show ? "Hide password" : "Show password";
});
