import { DOCUMENT_UPLOAD_TIMEOUT_MS, READ_TIMEOUT_MS } from "../config.js";
import { deleteInPython } from "../delete-route.js";
import { errorBody, failed } from "../python-errors.js";
import {
  Document,
  DocumentList,
  PythonRefusal,
  UploadResult,
  type DocumentFieldsRequest,
  type RefusalCode,
} from "./schemas.js";

const PYTHON_URL = process.env.PYTHON_URL ?? "http://localhost:8000";

// Python refused the upload with one of the known codes. The route passes it on; any other failure is a 502.
export class UploadRefused extends Error {
  constructor(
    readonly code: RefusalCode,
    readonly refusal: string,
  ) {
    super(`Python refused the upload: ${code}`);
  }
}

// Python refused a new field value because it is longer than the limit. The route passes the message on (a 400).
export class FieldTooLong extends Error {}

type DocumentFile = { bytes: Uint8Array } | { missing: "document" | "file" };

// Project 4.2: the calls to the Python service for documents. An interface, so tests can pass a fake.
export interface DocumentsClient {
  upload(name: string, bytes: Uint8Array): Promise<UploadResult>; // throws UploadRefused
  list(): Promise<Document[]>;
  fixFields(id: number, fields: DocumentFieldsRequest): Promise<Document | null>; // null: not this user's document
  file(id: number): Promise<DocumentFile>;
  remove(id: number): Promise<boolean>; // false: not this user's document
}

export const documentsClient: DocumentsClient = {
  async upload(name, bytes) {
    const form = new FormData();
    form.append("file", new Blob([bytes as BlobPart], { type: "application/pdf" }), name);
    const response = await fetch(`${PYTHON_URL}/documents`, {
      method: "POST",
      body: form,
      signal: AbortSignal.timeout(DOCUMENT_UPLOAD_TIMEOUT_MS), // reading 50 pages takes much longer than any other call
    });
    if (response.ok) return UploadResult.parse(await response.json());
    const refusal = PythonRefusal.safeParse(await errorBody(response.clone()));
    if (refusal.success) throw new UploadRefused(refusal.data.detail.code, refusal.data.detail.message);
    return failed(response, "/documents");
  },
  async list() {
    const response = await fetch(`${PYTHON_URL}/documents`, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
    if (!response.ok) return failed(response, "/documents");
    return DocumentList.parse(await response.json()).documents; // check Python's answer too
  },
  async fixFields(id, fields) {
    const response = await fetch(`${PYTHON_URL}/documents/${id}/fields`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
      signal: AbortSignal.timeout(READ_TIMEOUT_MS),
    });
    if (response.status === 404) return null;
    if (response.status === 422) {
      const body = (await errorBody(response.clone())) as { detail?: { code?: unknown; message?: unknown } } | null;
      if (body?.detail?.code === "too_long" && typeof body.detail.message === "string") throw new FieldTooLong(body.detail.message);
    }
    if (!response.ok) return failed(response, `/documents/${id}/fields`);
    return Document.parse(await response.json());
  },
  async file(id) {
    const response = await fetch(`${PYTHON_URL}/documents/${id}/file`, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
    if (response.status === 404) {
      const body = (await errorBody(response)) as { detail?: unknown } | null;
      return { missing: typeof body?.detail === "string" && body.detail.startsWith("The file is missing") ? "file" : "document" };
    }
    if (!response.ok) return failed(response, `/documents/${id}/file`);
    return { bytes: new Uint8Array(await response.arrayBuffer()) };
  },
  remove: (id) => deleteInPython(PYTHON_URL, `/documents/${id}`),
};
