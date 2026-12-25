import { useEffect, useRef, useState } from "react";
import { uploadDocument, UploadFailed, type UploadResult } from "./api";

export type Status = "waiting" | "reading" | "saved" | "already" | "refused" | "unsure";
export type Upload = { key: number; name: string; status: Status; message: string };

// What to tell the user about a PDF that was read. A page with no text (a scan) is saved but can't be searched.
function blankPagesNote(pages: number[]): string {
  if (pages.length === 0) return "";
  return ` ${pages.length === 1 ? `Page ${pages[0]} has` : `Pages ${pages.join(", ")} have`} no text, so ${pages.length === 1 ? "it is" : "they are"} not searchable.`;
}

function resultMessage(result: UploadResult): string {
  const first = result.created ? `${result.chunks} sections made searchable.` : "This file was saved before.";
  return first + blankPagesNote(result.blank_pages);
}

// Kept above the pages: an upload goes on while another page is shown. `finished` goes up as each batch ends.
export function useUploads() {
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [finished, setFinished] = useState(0);
  const busy = uploads.some((upload) => upload.status === "waiting" || upload.status === "reading");
  const nextKey = useRef(0);

  // Leaving the app must stop the waiting files: they would be sent with the next person's session.
  const leftApp = useRef(false);
  useEffect(() => {
    leftApp.current = false;
    return () => {
      leftApp.current = true;
    };
  }, []);

  function change(key: number, change: Partial<Upload>) {
    setUploads((all) => all.map((upload) => (upload.key === key ? { ...upload, ...change } : upload)));
  }

  // One file at a time: the AI service reads one PDF with the one local model.
  async function uploadAll(files: File[]) {
    const added = files.map((file) => ({ key: nextKey.current++, file }));
    setUploads((all) => [...added.map(({ key, file }) => ({ key, name: file.name, status: "waiting" as Status, message: "" })), ...all]);
    for (const { key, file } of added) {
      if (leftApp.current) return;
      change(key, { status: "reading" });
      try {
        const result = await uploadDocument(file);
        change(key, { status: result.created ? "saved" : "already", message: resultMessage(result) });
      } catch (failure) {
        const unsure = failure instanceof UploadFailed && failure.uncertain;
        change(key, { status: unsure ? "unsure" : "refused", message: failure instanceof UploadFailed ? failure.message : "Uploading failed. Are all 3 services running?" });
      }
      setFinished((n) => n + 1);
    }
  }

  return { uploads, busy, finished, uploadAll };
}
