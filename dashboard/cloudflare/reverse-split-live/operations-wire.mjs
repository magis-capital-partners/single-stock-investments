// The stored transport can be gzip. The decoded JSON is the receipt-bound report.
export const OPERATIONS_KEY = 'collector-dashboard/operations.json';
export const OPERATIONS_GZIP_TYPE = 'application/gzip';
const MAX_REPORT_BYTES = 16_000_000;

export async function operationsBody(object) {
  const body = object.body || await object.arrayBuffer();
  if (object.httpMetadata?.contentType !== OPERATIONS_GZIP_TYPE) return body;
  const stream = body instanceof ReadableStream ? body : new Response(body).body;
  let size = 0;
  return stream.pipeThrough(new DecompressionStream('gzip')).pipeThrough(new TransformStream({
    transform(chunk, controller) {
      size += chunk.byteLength;
      if (size > MAX_REPORT_BYTES) throw new Error('Operations report exceeds the decoded size limit');
      controller.enqueue(chunk);
    },
  }));
}

export async function readOperationsObject(object) {
  if (!object) return null;
  if (object.httpMetadata?.contentType !== OPERATIONS_GZIP_TYPE && object.json) return object.json();
  return new Response(await operationsBody(object)).json();
}
