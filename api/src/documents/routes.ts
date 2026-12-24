import { Router, type Response as ExpressResponse } from "express";
import { Readable } from "node:stream";
import { MAX_UPLOAD_BYTES } from "../config.js";
import { deleteRoute } from "../delete-route.js";
import { refusedNoSession } from "../python.js";
import { ranOutOfTime, sendFailure } from "../python-errors.js";
import { FieldTooLong, UploadRefused, type DocumentsClient } from "./python-client.js";
import { DocumentFieldsRequest, REFUSALS, type RefusalCode } from "./schemas.js";

const BODY_CAP = MAX_UPLOAD_BYTES + 100_000; // the file and the multipart framing, like Python's UPLOAD_BODY_BYTES
const PDF_START = new TextEncoder().encode("%PDF-");
const NOT_AVAILABLE = "The documents service is not available.";

// The refusals this API makes itself, before Python sees the file. The messages are the spec's "Refusals" (Python says the same).
const OWN_MESSAGES = {
  not_pdf: "This file is not a PDF. Upload a PDF.",
  too_large: "This PDF is larger than 10 MB.",
  empty: "This file is empty.",
} as const;

function refuse(res: ExpressResponse, code: RefusalCode, message: string): void {
  res.status(REFUSALS[code]).json({ detail: { code, message } }); // Python's body shape, so the page reads one
}

// A bad upload (no file, two files, not multipart): the same coded body as Python's, so the page reads one shape.
function badUpload(res: ExpressResponse): void {
  refuse(res, "bad_upload", "Upload exactly one PDF file.");
}

const startsLikePdf = (bytes: Uint8Array) => PDF_START.every((byte, index) => bytes[index] === byte);

// /api/documents (upload, list), /api/documents/:id (delete), and its /fields and /file.
export function documentsRoutes(python: DocumentsClient): Router {
  const router = Router();

  router.post("/api/documents", async (req, res) => {
    const type = req.headers["content-type"] ?? "";
    if (!/^multipart\/form-data;\s*boundary=/i.test(type)) {
      badUpload(res);
      return;
    }
    const declared = Number(req.headers["content-length"]);
    if (Number.isFinite(declared) && declared > BODY_CAP) {
      refuse(res, "too_large", OWN_MESSAGES.too_large); // refused before a byte is read
      return;
    }

    // Count the bytes as they arrive, so a body sent in chunks with no Content-Length can't get past the limit either.
    let seen = 0;
    let overflow = false;
    const counted = (Readable.toWeb(req) as ReadableStream<Uint8Array>).pipeThrough(
      new TransformStream<Uint8Array, Uint8Array>({
        transform(chunk, controller) {
          seen += chunk.length;
          if (seen > BODY_CAP) {
            overflow = true;
            controller.error(new Error("body too large"));
          } else {
            controller.enqueue(chunk);
          }
        },
      }),
    );

    let form: FormData;
    try {
      form = await new Response(counted, { headers: { "content-type": type } }).formData();
    } catch {
      if (overflow) refuse(res, "too_large", OWN_MESSAGES.too_large);
      else badUpload(res);
      return;
    }

    const entries = [...form.entries()];
    const [first] = entries;
    if (entries.length !== 1 || first[0] !== "file" || typeof first[1] === "string") {
      badUpload(res);
      return;
    }
    const file = first[1];
    if (file.size === 0) {
      refuse(res, "empty", OWN_MESSAGES.empty);
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      refuse(res, "too_large", OWN_MESSAGES.too_large);
      return;
    }
    const bytes = new Uint8Array(await file.arrayBuffer());
    if (!startsLikePdf(bytes)) {
      refuse(res, "not_pdf", OWN_MESSAGES.not_pdf); // by content, never by the name or the type the client sent
      return;
    }

    try {
      res.json(await python.upload(file.name, bytes));
    } catch (error) {
      if (error instanceof UploadRefused) {
        refuse(res, error.code, error.refusal);
        return;
      }
      if (refusedNoSession(res, error)) return;
      console.error(error);
      if (ranOutOfTime(error)) {
        // Python may still finish and save it, so say that: the same file again then answers "already saved".
        res.status(504).json({ error: "Reading this PDF took too long. It may still finish: check your documents, then try again." });
        return;
      }
      res.status(502).json({ error: "The AI service is not available." });
    }
  });

  router.get("/api/documents", async (_req, res) => {
    try {
      res.json({ documents: await python.list() });
    } catch (error) {
      sendFailure(res, error, NOT_AVAILABLE);
    }
  });

  router.put("/api/documents/:id/fields", async (req, res) => {
    const id = Number(req.params.id);
    const parsed = DocumentFieldsRequest.safeParse(req.body);
    if (!Number.isInteger(id) || id < 1 || !parsed.success) {
      res.status(400).json({ error: "Invalid document id or fields." });
      return;
    }
    try {
      const document = await python.fixFields(id, parsed.data);
      if (document === null) {
        res.status(404).json({ error: "Document not found." });
        return;
      }
      res.json(document);
    } catch (error) {
      if (error instanceof FieldTooLong) {
        res.status(400).json({ error: error.message });
        return;
      }
      sendFailure(res, error, NOT_AVAILABLE);
    }
  });

  router.delete("/api/documents/:id", deleteRoute("document", (id) => python.remove(id)));

  router.get("/api/documents/:id/file", async (req, res) => {
    const id = Number(req.params.id);
    if (!Number.isInteger(id) || id < 1) {
      res.status(400).json({ error: "Invalid document id." });
      return;
    }
    try {
      const file = await python.file(id);
      if ("missing" in file) {
        res.status(404).json({
          error: file.missing === "file" ? "The file is missing. Upload it again." : "Document not found.",
        });
        return;
      }
      // Set here, never copied from Python: the file is only ever served as a PDF, with a name that is not the original.
      res
        .status(200)
        .set({
          "Content-Type": "application/pdf",
          "Content-Disposition": `inline; filename="document-${id}.pdf"`,
          "X-Content-Type-Options": "nosniff",
        })
        .send(Buffer.from(file.bytes));
    } catch (error) {
      sendFailure(res, error, NOT_AVAILABLE);
    }
  });

  return router;
}
