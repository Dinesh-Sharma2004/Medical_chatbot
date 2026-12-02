import { useCallback, useEffect, useRef, useState } from "react";
import { requestApi, API_BASE } from "../api";

export function useMultiUpload(token) {
  const transferRequest = useRef(null);
  useEffect(() => () => transferRequest.current?.abort(), []);
  const [library, setLibrary] = useState(null);
  const [jobs, setJobs] = useState({});
  const [error, setError] = useState("");
  const [transfer, setTransfer] = useState(null);
  const [revision, refresh] = useState(0);
  const reload = useCallback(() => refresh((n) => n + 1), []);
  useEffect(() => {
    let stopped = false,
      timer;
    async function poll() {
      let delay = 3000;
      try {
        const [data, summary] = await Promise.all([
          requestApi(token, "/documents"),
          requestApi(token, "/storage/summary").catch(() => null),
        ]);
        data.summary = summary;
        const ids = [
          ...new Set(
            data.documents
              .filter((d) =>
                ["processing", "queued", "committing"].includes(d.status),
              )
              .map((d) => d.job_id),
          ),
        ];
        const failedJobs = data.documents
          .filter((d) => d.status === "error" && d.job_id)
          .map((d) => d.job_id);
        const states = await Promise.all(
          [...new Set([...ids, ...failedJobs])].map(async (id) => [
            id,
            await requestApi(token, "/upload/status/" + id).catch((error) => {
              // Failed documents outlive their queue records.
              if (failedJobs.includes(id)) return null;
              throw error;
            }),
          ]),
        );
        if (!stopped) {
          setLibrary(data);
          setJobs(Object.fromEntries(states));
          setError("");
        }
        if (
          !ids.length &&
          !data.documents.some((d) => d.status === "uploading")
        )
          delay = 30000;
      } catch (e) {
        if (!stopped) {
          setError(e.message);
          setLibrary((previous) => previous && { ...previous, summary: null });
        }
        delay = 8000;
      }
      if (!stopped) timer = setTimeout(poll, delay);
    }
    poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [token, revision]);
  async function uploadFiles(files, reservationId) {
    if (
      !files.length ||
      files.some((f) => !f.name.toLowerCase().endsWith(".pdf"))
    )
      throw new Error("Choose PDF files");
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    form.append("reservation_id", reservationId);
    setTransfer(0);
    try {
      return await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        transferRequest.current = xhr;
        xhr.onabort = () => reject(new Error("PDF transfer canceled."));
        xhr.open("POST", API_BASE + "/api/upload/batch");
        xhr.setRequestHeader("Authorization", "Bearer " + token);
        xhr.upload.onprogress = (e) =>
          setTransfer(
            e.lengthComputable ? Math.round((100 * e.loaded) / e.total) : -1,
          );
        xhr.onerror = () => reject(new Error("Upload connection failed"));
        xhr.onload = () => {
          try {
            const body = JSON.parse(xhr.responseText);
            if (xhr.status >= 200 && xhr.status < 300) resolve(body);
            else reject(new Error(body.detail || "Upload rejected"));
          } catch {
            reject(new Error("Upload response could not be read"));
          }
        };
        xhr.send(form);
      });
    } finally {
      transferRequest.current = null;
      setTransfer(null);
      reload();
    }
  }
  return {
    library,
    jobs,
    cancelTransfer: () => transferRequest.current?.abort(),
    uploadFiles,
    transfer,
    error,
    reload,
  };
}
