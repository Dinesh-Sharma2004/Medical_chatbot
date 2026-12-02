import React, { useState, useEffect } from "react";

let toastId = 0;

// Exported function exactly how UploadPage needs it
export function pushToast({ title, msg, type = "info" }) {
  window.dispatchEvent(
    new CustomEvent("medibot_toast", {
      detail: {
        id: ++toastId,
        title,
        msg,
        type,
      },
    }),
  );
}

export default function ToastContainer() {
  const [toasts, setToasts] = useState([]);

  useEffect(() => {
    const handler = (e) => {
      const toast = e.detail;
      setToasts((prev) => [...prev, toast]);

      // Auto-remove after 4s
      setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.id !== toast.id));
      }, 4000);
    };

    window.addEventListener("medibot_toast", handler);
    return () => window.removeEventListener("medibot_toast", handler);
  }, []);

  return (
    <aside aria-live="polite" className="toasts">
      {toasts.map((t) => (
        <div key={t.id} className="panel">
          <strong>{t.title}</strong>
          <p>{t.msg}</p>
        </div>
      ))}
    </aside>
  );
}
