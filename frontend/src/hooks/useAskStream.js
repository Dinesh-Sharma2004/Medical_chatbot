import { useCallback, useRef, useState } from "react";
import { askStream } from "../api";

const REQUEST_TIMEOUT_MS = 100_000;

function stripInvisibleModelOutput(text = "") {
  let clean = text.replace(/<think>[\s\S]*?<\/think>/g, "");
  const danglingThinkIdx = clean.indexOf("<think>");
  if (danglingThinkIdx >= 0) {
    clean = clean.substring(0, danglingThinkIdx);
  }
  return clean.trim();
}

function recentTurns(messages = []) {
  const turns = [];
  let remaining = 32000;
  for (const m of messages.slice(-24).reverse()) {
    if (!m.content || (m.role !== "user" && m.status !== "completed")) continue;
    const content = m.content.slice(0, Math.min(6000, remaining));
    turns.unshift({ role: m.role === "user" ? "user" : "assistant", content });
    remaining -= content.length;
    if (!remaining) break;
  }
  return turns;
}

export function useAskStream(token) {
  const [isLoading, setIsLoading] = useState(false);
  const controllerRef = useRef(null);

  const ask = useCallback(
    async (
      question,
      mode,
      {
        requestId,
        provider,
        model,
        study_style,
        history,
        document_id,
        document_ids,
        collection_id,
        fallback_provider,
        fallback_model,
        onChunk,
        onDone,
        onError,
      },
    ) => {
      setIsLoading(true);

      if (controllerRef.current) {
        try {
          controllerRef.current.abort();
        } catch {}
      }

      const controller = new AbortController();
      controllerRef.current = controller;

      let sources = [];
      let accumulatedText = "";

      // Leave room for the backend to load a cold embedding model and generate a response.
      const timeoutId = setTimeout(() => {
        if (controllerRef.current !== controller) return;
        controller.abort();
        setIsLoading(false);
        onError(
          "Generation timed out. Try again or choose another configured model.",
          true,
        ); // true = isTimeout
      }, REQUEST_TIMEOUT_MS);

      try {
        const response = await askStream(question, mode, {
          signal: controller.signal,
          token,
          requestId,
          provider,
          model,
          study_style,
          document_id,
          document_ids,
          collection_id,
          fallback_provider,
          fallback_model,
          history: recentTurns(history),
        });

        if (!response.ok) {
          clearTimeout(timeoutId);
          const errText = await response.text().catch(() => "Stream failed");
          setIsLoading(false);
          onError(errText, false);
          return;
        }

        if (controllerRef.current !== controller) return;
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        while (true) {
          const { done, value } = await reader.read();
          if (controllerRef.current !== controller) return;
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop();

          for (let line of lines) {
            if (!line.trim()) continue;
            let obj;
            try {
              obj = JSON.parse(line);
            } catch {
              continue;
            }

            if (obj.type === "sources") {
              sources = obj.sources || [];
              onChunk(accumulatedText, sources);
              continue;
            }

            if (obj.type === "partial") {
              const chunk = obj.text || "";
              if (chunk) {
                accumulatedText += chunk;
                onChunk(accumulatedText, sources);
              }
              continue;
            }

            if (obj.type === "done") {
              clearTimeout(timeoutId);
              const finalText = obj.text?.trim() || accumulatedText;
              if (stripInvisibleModelOutput(finalText))
                onDone(finalText, sources, obj);
              else onError("The provider returned an empty answer.");
              setIsLoading(false);
              controllerRef.current = null;
              return;
            }

            if (obj.type === "error") {
              clearTimeout(timeoutId);
              setIsLoading(false);
              onError(obj.message, false);
              controllerRef.current = null;
              return;
            }
          }
        }

        clearTimeout(timeoutId);
        onError("The stream ended before the answer was complete.");
        setIsLoading(false);
      } catch (err) {
        clearTimeout(timeoutId);
        if (controllerRef.current !== controller) return;
        setIsLoading(false);
        if (err.name === "AbortError") {
          // Request aborted cleanly
        } else {
          onError(err.message, false);
        }
      } finally {
        clearTimeout(timeoutId);
        if (controllerRef.current === controller) controllerRef.current = null;
      }
    },
    [token],
  );

  const cancel = useCallback(() => {
    if (controllerRef.current) {
      controllerRef.current.abort();
      controllerRef.current = null;
      setIsLoading(false);
    }
  }, []);

  return { ask, isLoading, cancel };
}
