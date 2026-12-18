// Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later
// The neon of the logo lights once per session. A classic script in the head: it runs before the first paint.
try { if (sessionStorage.getItem("llmw2-lit")) document.documentElement.classList.add("lit"); else sessionStorage.setItem("llmw2-lit", "1"); } catch (e) {}
