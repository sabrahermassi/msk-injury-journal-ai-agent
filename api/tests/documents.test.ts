import { describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { FieldTooLong, UploadRefused, type DocumentsClient } from "../src/documents/python-client.js";
import type { Document, DocumentFieldsRequest, RefusalCode } from "../src/documents/schemas.js";
import { MAX_UPLOAD_BYTES } from "../src/config.js";
import { fromPage } from "./from-page.js";

const DOCUMENT: Document = {
  id: 3,
  title: "knee.pdf",
  page_count: 2,
  doc_date: "2024-03-12",
  doctor: "Dr. Priya Venn",
  clinic: null,
  diagnosis: "Suspected medial meniscus strain.",
  medications: null,
  follow_ups: null,
  body_part: "left knee",
  doc_type: "report",
};
const PDF = Buffer.from("%PDF-1.4\n1 0 obj\n<<>>\nendobj\n");
const FIELDS: DocumentFieldsRequest = {
  doc_date: "2024-03-12",
  doctor: "Dr. X",
  clinic: null,
  diagnosis: null,
  medications: "Naproxen 500 mg",
  follow_ups: null,
  body_part: "left knee",
  doc_type: "letter",
};

type Fake = DocumentsClient & { uploads: { name: string; bytes: Uint8Array }[]; fixed: [number, DocumentFieldsRequest][] };

function fakePython(overrides: Partial<DocumentsClient> = {}): Fake {
  const uploads: Fake["uploads"] = [];
  const fixed: Fake["fixed"] = [];
  return {
    uploads,
    fixed,
    async upload(name, bytes) {
      uploads.push({ name, bytes });
      return { document: DOCUMENT, created: true, chunks: 4, blank_pages: [] };
    },
    async list() {
      return [DOCUMENT];
    },
    async fixFields(id, fields) {
      fixed.push([id, fields]);
      return id === 3 ? { ...DOCUMENT, ...fields } : null;
    },
    async file(id) {
      if (id === 3) return { bytes: new Uint8Array(PDF) };
      return { missing: id === 4 ? "file" : "document" };
    },
    async remove(id) {
      return id === 3;
    },
    ...overrides,
  };
}

const app = (python: DocumentsClient) => createApp({ documents: python });

describe("POST /api/documents", () => {
  it("sends one PDF to Python with its name and bytes, and returns Python's answer", async () => {
    const python = fakePython();
    const response = await fromPage(app(python)).post("/api/documents").attach("file", PDF, "knee.pdf");
    expect(response.status).toBe(200);
    expect(response.body).toEqual({ document: DOCUMENT, created: true, chunks: 4, blank_pages: [] });
    expect(python.uploads).toHaveLength(1);
    expect(python.uploads[0].name).toBe("knee.pdf");
    expect(Buffer.from(python.uploads[0].bytes)).toEqual(PDF);
  });

  it("decides by the content, not by the name or the type the client sends", async () => {
    const python = fakePython();
    const response = await fromPage(app(python)).post("/api/documents").attach("file", Buffer.from("PK\u0003\u0004 zip"), {
      filename: "report.pdf",
      contentType: "application/pdf",
    });
    expect(response.status).toBe(415);
    expect(response.body).toEqual({ detail: { code: "not_pdf", message: "This file is not a PDF. Upload a PDF." } });
    expect(python.uploads).toEqual([]);
  });

  it("refuses an empty file with its code and does not call Python", async () => {
    const python = fakePython();
    const response = await fromPage(app(python)).post("/api/documents").attach("file", Buffer.alloc(0), "empty.pdf");
    expect(response.status).toBe(422);
    expect(response.body.detail.code).toBe("empty");
    expect(python.uploads).toEqual([]);
  });

  it("refuses a file over 10 MB as too_large and does not call Python", async () => {
    const python = fakePython();
    const big = Buffer.concat([PDF, Buffer.alloc(MAX_UPLOAD_BYTES)]);
    const response = await fromPage(app(python)).post("/api/documents").attach("file", big, "big.pdf");
    expect(response.status).toBe(413);
    expect(response.body.detail.code).toBe("too_large");
    expect(python.uploads).toEqual([]);
  });

  it("counts the bytes as they arrive when there is no Content-Length", async () => {
    const python = fakePython();
    const boundary = "b123";
    const server = app(python).listen(0);
    try {
      const { port } = server.address() as { port: number };
      const head = `--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n%PDF-1.4\n`;
      const chunk = Buffer.alloc(1_000_000, "0");
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(Buffer.from(head));
          for (let sent = 0; sent < MAX_UPLOAD_BYTES + 400_000; sent += chunk.length) controller.enqueue(chunk);
          controller.enqueue(Buffer.from(`\r\n--${boundary}--\r\n`));
          controller.close();
        },
      });
      const response = await fetch(`http://127.0.0.1:${port}/api/documents`, {
        method: "POST",
        headers: { Origin: "http://localhost:5173", "content-type": `multipart/form-data; boundary=${boundary}` },
        body,
        duplex: "half",
      } as RequestInit);
      expect(response.status).toBe(413);
      expect(((await response.json()) as { detail: { code: string } }).detail.code).toBe("too_large");
    } finally {
      server.close();
    }
    expect(python.uploads).toEqual([]);
  });

  it("refuses no file, a second file, another field and a body that is not multipart", async () => {
    const python = fakePython();
    const wrong = { detail: { code: "bad_upload", message: "Upload exactly one PDF file." } };
    const none = await fromPage(app(python)).post("/api/documents").field("note", "hello");
    const two = await fromPage(app(python)).post("/api/documents").attach("file", PDF, "a.pdf").attach("file", PDF, "b.pdf");
    const extra = await fromPage(app(python)).post("/api/documents").field("user_id", "someone").attach("file", PDF, "a.pdf");
    const otherField = await fromPage(app(python)).post("/api/documents").attach("upload", PDF, "a.pdf");
    const json = await fromPage(app(python)).post("/api/documents").send({ file: "x" });
    for (const response of [none, two, extra, otherField, json]) {
      expect(response.status).toBe(400);
      expect(response.body).toEqual(wrong);
    }
    expect(python.uploads).toEqual([]);
  });

  it.each<[RefusalCode, number]>([
    ["too_many_pages", 422],
    ["no_text", 422],
    ["unreadable", 422],
    ["fields_failed", 503],
    ["model_down", 503],
    ["save_failed", 500],
  ])("passes Python's refusal %s on with its status %i and its message", async (code, status) => {
    const python = fakePython({
      async upload() {
        throw new UploadRefused(code, `Python's words for ${code}.`);
      },
    });
    const response = await fromPage(app(python)).post("/api/documents").attach("file", PDF, "a.pdf");
    expect(response.status).toBe(status);
    expect(response.body).toEqual({ detail: { code, message: `Python's words for ${code}.` } });
  });

  it("answers 502 when Python fails some other way, and never shows the reason", async () => {
    const python = fakePython({
      async upload() {
        throw new Error("Python service answered 500 on /documents");
      },
    });
    const response = await fromPage(app(python)).post("/api/documents").attach("file", PDF, "a.pdf");
    expect(response.status).toBe(502);
    expect(response.body).toEqual({ error: "The AI service is not available." });
  });
});

describe("a slow upload", () => {
  it("says it took too long, and that it may still finish", async () => {
    const python = fakePython({
      async upload() {
        throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
      },
    });
    const response = await fromPage(app(python)).post("/api/documents").attach("file", PDF, "a.pdf");
    expect(response.status).toBe(504);
    expect(response.body.error).toContain("may still finish");
  });
});

describe("GET /api/documents", () => {
  it("lists the documents", async () => {
    expect((await fromPage(app(fakePython())).get("/api/documents")).body).toEqual({ documents: [DOCUMENT] });
  });

  it("answers 502 when Python fails", async () => {
    const python = fakePython({
      async list() {
        throw new Error("down");
      },
    });
    const response = await fromPage(app(python)).get("/api/documents");
    expect(response.status).toBe(502);
    expect(response.body).toEqual({ error: "The documents service is not available." });
  });
});

describe("PUT /api/documents/:id/fields", () => {
  it("sends the 8 fields to Python and returns the corrected document", async () => {
    const python = fakePython();
    const response = await fromPage(app(python)).put("/api/documents/3/fields").send(FIELDS);
    expect(response.status).toBe(200);
    expect(response.body).toEqual({ ...DOCUMENT, ...FIELDS });
    expect(python.fixed).toEqual([[3, FIELDS]]);
  });

  it("answers 404 for a document that is not this user's", async () => {
    const response = await fromPage(app(fakePython())).put("/api/documents/9/fields").send(FIELDS);
    expect(response.status).toBe(404);
    expect(response.body).toEqual({ error: "Document not found." });
  });

  it.each([
    ["a missing field", { ...FIELDS, clinic: undefined }],
    ["an unknown field", { ...FIELDS, patient: "Alex" }],
    ["a bad type", { ...FIELDS, doc_type: "scan" }],
    ["a date that does not exist", { ...FIELDS, doc_date: "2024-02-30" }],
    ["a NUL character", { ...FIELDS, doctor: "a\u0000b" }],
  ])("rejects %s with 400 and never calls Python", async (_name, body) => {
    const python = fakePython();
    const response = await fromPage(app(python)).put("/api/documents/3/fields").send(body);
    expect(response.status).toBe(400);
    expect(python.fixed).toEqual([]);
  });

  it("lets a long value through to Python, which knows what is saved, and passes its refusal on as a 400", async () => {
    const python = fakePython({
      async fixFields() {
        throw new FieldTooLong("The clinic is longer than 200 characters. Shorten it.");
      },
    });
    const response = await fromPage(app(python)).put("/api/documents/3/fields").send({ ...FIELDS, clinic: "x".repeat(201) });
    expect(response.status).toBe(400);
    expect(response.body).toEqual({ error: "The clinic is longer than 200 characters. Shorten it." });
  });

  it("sends a long value to Python when it is unchanged by this edit (Python decides)", async () => {
    const python = fakePython();
    const response = await fromPage(app(python)).put("/api/documents/3/fields").send({ ...FIELDS, clinic: "x".repeat(250) });
    expect(response.status).toBe(200);
    expect(python.fixed).toHaveLength(1);
  });

  it.each(["abc", "0", "-1", "1.5"])("rejects the id %s with 400", async (id) => {
    const python = fakePython();
    expect((await fromPage(app(python)).put(`/api/documents/${id}/fields`).send(FIELDS)).status).toBe(400);
    expect(python.fixed).toEqual([]);
  });
});

describe("GET /api/documents/:id/file", () => {
  it("serves the file only as a PDF, with a name that is not the original", async () => {
    const response = await fromPage(app(fakePython())).get("/api/documents/3/file").buffer(true);
    expect(response.status).toBe(200);
    expect(response.headers["content-type"]).toBe("application/pdf");
    expect(response.headers["content-disposition"]).toBe('inline; filename="document-3.pdf"');
    expect(response.headers["x-content-type-options"]).toBe("nosniff");
    expect(Buffer.from(response.body)).toEqual(PDF);
  });

  it("tells a missing document from a missing file, and rejects a bad id", async () => {
    const python = fakePython();
    expect((await fromPage(app(python)).get("/api/documents/9/file")).body).toEqual({ error: "Document not found." });
    expect((await fromPage(app(python)).get("/api/documents/4/file")).body).toEqual({
      error: "The file is missing. Upload it again.",
    });
    expect((await fromPage(app(python)).get("/api/documents/abc/file")).status).toBe(400);
  });

  it("answers 502 when Python fails", async () => {
    const python = fakePython({
      async file() {
        throw new Error("down");
      },
    });
    expect((await fromPage(app(python)).get("/api/documents/3/file")).status).toBe(502);
  });
});

describe("DELETE /api/documents/:id", () => {
  it("answers 204 with no body, 404 for an unknown document", async () => {
    const deleted = await fromPage(app(fakePython())).delete("/api/documents/3");
    expect(deleted.status).toBe(204);
    expect(deleted.text).toBe("");
    const unknown = await fromPage(app(fakePython())).delete("/api/documents/9");
    expect(unknown.status).toBe(404);
    expect(unknown.body).toEqual({ error: "Document not found." });
  });

  it.each(["abc", "0", "-1", "1.5"])("refuses the id %s and does not call Python", async (id) => {
    const asked: number[] = [];
    const python = fakePython({ remove: async (asking) => asked.push(asking) > 0 });
    expect((await fromPage(app(python)).delete(`/api/documents/${id}`)).status).toBe(400);
    expect(asked).toEqual([]);
  });
});
