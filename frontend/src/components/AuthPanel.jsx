import React, { useEffect, useRef, useState } from "react";
import { Eye, EyeOff } from "lucide-react";
import {
  getAuthConfig,
  loginUser,
  loginWithGoogle,
  registerUser,
} from "../api";
import { pushToast } from "./ToastContainer";

const GOOGLE_SCRIPT = "https://accounts.google.com/gsi/client";

function loadGoogleScript() {
  if (window.google?.accounts?.id) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const existing = document.querySelector(`script[src="${GOOGLE_SCRIPT}"]`);
    if (existing) {
      existing.addEventListener("load", resolve, { once: true });
      existing.addEventListener("error", reject, { once: true });
      return;
    }
    const script = document.createElement("script");
    script.src = GOOGLE_SCRIPT;
    script.async = true;
    script.defer = true;
    script.onload = resolve;
    script.onerror = reject;
    document.head.appendChild(script);
  });
}

export default function AuthPanel({ token, onAuth }) {
  const [mode, setMode] = useState("login");
  const [form, setForm] = useState({ name: "", email: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [googleClientId, setGoogleClientId] = useState("");
  const googleRef = useRef(null);

  useEffect(() => {
    getAuthConfig()
      .then((cfg) => setGoogleClientId(cfg.google_client_id || ""))
      .catch(() => setGoogleClientId(""));
  }, []);

  useEffect(() => {
    if (!googleClientId || !googleRef.current || token) return;
    let mounted = true;
    loadGoogleScript()
      .then(() => {
        if (!mounted || !window.google?.accounts?.id) return;
        window.google.accounts.id.initialize({
          client_id: googleClientId,
          callback: async ({ credential }) => {
            try {
              const session = await loginWithGoogle(credential);
              onAuth(session);
              pushToast({
                type: "success",
                title: "Signed in",
                msg: "Google authentication connected",
              });
            } catch (err) {
              pushToast({
                type: "error",
                title: "Google sign-in failed",
                msg: err.message,
              });
            }
          },
        });
        googleRef.current.innerHTML = "";
        window.google.accounts.id.renderButton(googleRef.current, {
          theme: "outline",
          size: "large",
          width: 280,
          text: "continue_with",
        });
      })
      .catch(() => {});
    return () => {
      mounted = false;
    };
  }, [googleClientId, onAuth, token]);

  async function submit(e) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const session =
        mode === "register"
          ? await registerUser(form)
          : await loginUser({ email: form.email, password: form.password });
      onAuth(session);
      pushToast({
        type: "success",
        title: "Signed in",
        msg: "Your document library is ready",
      });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-box">
      <div className="segmented">
        {["login", "register"].map((m) => (
          <button key={m} aria-pressed={mode === m} onClick={() => setMode(m)}>
            {m === "login" ? "Sign in" : "Create account"}
          </button>
        ))}
      </div>
      <form onSubmit={submit}>
        {mode === "register" && (
          <label>
            Name
            <input
              required
              autoComplete="name"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </label>
        )}
        <label>
          Email
          <input
            required
            type="email"
            autoComplete="email"
            value={form.email}
            onChange={(e) => setForm({ ...form, email: e.target.value })}
          />
        </label>
        <label>
          Password
          <span className="password">
            <input
              required
              minLength={6}
              autoComplete={
                mode === "register" ? "new-password" : "current-password"
              }
              type={showPassword ? "text" : "password"}
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
            />
            <button
              type="button"
              className="iconbutton"
              aria-label={showPassword ? "Hide password" : "Show password"}
              onClick={() => setShowPassword(!showPassword)}
            >
              {showPassword ? <EyeOff /> : <Eye />}
            </button>
          </span>
        </label>
        {error && <p role="alert">{error}</p>}
        <button className="primary" disabled={busy}>
          {busy
            ? "Please wait…"
            : mode === "register"
              ? "Create account"
              : "Sign in"}
        </button>
      </form>
      {googleClientId && <div ref={googleRef} />}
    </div>
  );
}
