import { expect, test, type APIRequestContext } from "@playwright/test";

import { DEMO, PASSWORD } from "./support/auth";

/**
 * The storage round trip, against the deployed stack.
 *
 * Why this file exists: nothing in the suite ever wrote a byte to the object store, so a stack that
 * came up green could still fail the first time a client uploaded anything - the bucket the API is
 * pointed at is created by the deployment (deploy/docker-compose.yml, `minio-init`) and by nothing
 * in the application. A storage path that no test exercises is a storage path that fails at the
 * customer.
 *
 * Both cases go through the API the browser talks to (`E2E_BASE_URL`, i.e. nginx -> api), not
 * through a direct connection, and both assert on what came back:
 *
 *   1. an upload is written by the API (`intake.store_upload` -> `storage.put`) and the parsed
 *      mapping comes back;
 *   2. a supplier reply that carries an attachment is written, then read back *inside the same
 *      request* by the extraction pipeline (`extraction.ingest_inbound` -> `storage.get`), and the
 *      extraction it produced is returned. If the bytes could not be read back, that request is a
 *      500 - so a 200 with an extraction id is the round trip.
 *
 * Which adapter answers depends on the deployment: LocalStorage on a dev-shaped stack, S3/MinIO
 * where an object store is wired. The same two requests exercise either.
 */

async function bearer(request: APIRequestContext, email: string): Promise<Record<string, string>> {
  const response = await request.post("/api/v1/auth/login", {
    data: { email, password: PASSWORD },
  });
  expect(response.ok(), `sign-in for ${email} answered ${response.status()}`).toBeTruthy();
  const body = (await response.json()) as { access_token?: string };
  expect(body.access_token, "the API must return an access token").toBeTruthy();
  return { authorization: `Bearer ${body.access_token}` };
}

test.describe("object storage", () => {
  test("an uploaded spreadsheet is written to storage and parsed back", async ({ request }) => {
    const headers = await bearer(request, DEMO.manager);

    // A real file, not a string: the endpoint takes multipart and the bytes are what get stored.
    const csv = Buffer.from(
      "Description,Quantity,Unit,Unit price\n" +
        "Reinforcing steel bar 12mm B500B,40,ton,21000\n" +
        "Binding wire,200,kg,45\n",
      "utf8",
    );

    const response = await request.post("/api/v1/intake/excel/preview", {
      headers,
      multipart: {
        file: { name: "storage-round-trip.csv", mimeType: "text/csv", buffer: csv },
      },
    });
    const body = await response.json();
    expect(response.status(), `upload answered ${JSON.stringify(body).slice(0, 300)}`).toBe(200);
    expect(body.attachment_id, "the upload must be recorded as an attachment").toBeTruthy();
    expect(body.stats?.rows ?? 0, "the data rows must be parsed").toBeGreaterThanOrEqual(2);
    // Every row this file holds is complete: a description, a quantity, a unit and a price. So a
    // row the mapper rejects is a bug in the mapper, not a property of the file - and this is the
    // assertion that says so. `_match_field` walks COLUMN_SYNONYMS in dict order, `uom` precedes
    // `target_price`, its first synonym is "unit", and the match is a substring test, so the header
    // "Unit price" maps to `uom` and every row comes back UNKNOWN_UOM. When that is fixed this goes
    // green; until then it is the acceptance test for the fix, not a test to relax.
    expect(body.stats?.valid ?? 0, "every complete row must survive the mapping").toBe(body.stats?.rows ?? 0);
  });

  test("a supplier reply with an attachment is stored and read back for extraction", async ({ request }) => {
    const headers = await bearer(request, DEMO.manager);

    const rfqs = await request.get("/api/v1/rfqs?page_size=1", { headers });
    expect(rfqs.ok()).toBeTruthy();
    // `items[0]` keeps `| undefined` under strict TypeScript; the cast is the pattern
    // cross-tenant.spec.ts already uses, and the assertion below is what makes it true at runtime.
    const rfq = ((await rfqs.json()) as { items: Array<{ id: string; code: string }> }).items[0] as {
      id: string;
      code: string;
    };
    expect(rfq?.id, "the demo tenant must hold at least one RFQ").toBeTruthy();

    const suppliers = await request.get("/api/v1/suppliers?page_size=1", { headers });
    expect(suppliers.ok()).toBeTruthy();
    const supplier = ((await suppliers.json()) as { items: Array<{ id: string }> }).items[0] as {
      id: string;
    };
    expect(supplier?.id, "the demo tenant must hold at least one supplier").toBeTruthy();

    // kind=excel makes the API build a real workbook, store it through the storage adapter, and then
    // hand the stored bytes to the extraction pipeline - the write and the read in one request.
    const reply = await request.post(`/api/v1/rfqs/${rfq.id}/simulate-reply`, {
      headers,
      data: { supplier_id: supplier.id, kind: "excel", unit_price: "21500", lead_time_days: 21 },
    });
    const body = (await reply.json()) as {
      matched?: boolean;
      extractions?: string[];
      offers?: string[];
      detail?: string;
    };
    expect(
      reply.status(),
      `simulate-reply answered ${reply.status()} for ${rfq.code}: ${JSON.stringify(body).slice(0, 400)}`,
    ).toBe(200);
    expect(body.matched, "the reply must match the RFQ it names").toBe(true);
    expect(
      body.extractions?.length ?? 0,
      "the attachment must have been read back and extracted (no extraction means the bytes never came back)",
    ).toBeGreaterThan(0);
  });
});
