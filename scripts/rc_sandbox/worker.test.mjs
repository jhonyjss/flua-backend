import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';
import worker from './worker.mjs';

const RC_AUTH = 'Bearer ' + randomUUID();
const TX_KEY = randomUUID();
const event = { environment: 'SANDBOX', type: 'NON_RENEWING_PURCHASE', store: 'APP_STORE',
  product_id: 'flueai_plantao_20', app_id: 'appbb327193cd', transaction_id: 'fixture-order',
  id: 'fixture-event', app_user_id: 'private-user', event_timestamp_ms: Date.now() };

function fixture() {
  const db = new DatabaseSync(':memory:');
  db.exec(readFileSync(new URL('schema.sql', import.meta.url), 'utf8'));
  const DB = { prepare(sql) {
    const stmt = db.prepare(sql);
    return { run: () => stmt.run(), bind: (...args) => ({ run: () => stmt.run(...args) }) };
  } };
  const send = async (overrides = {}, auth = RC_AUTH) => {
    const request = new Request('https://example.test/revenuecat', { method: 'POST',
      headers: { Authorization: auth, 'Content-Type': 'application/json; charset=utf-8' },
      body: JSON.stringify({ event: { ...event, ...overrides } }) });
    return (await worker.fetch(request, { RC_AUTH, TX_KEY, DB })).status;
  };
  return { db, DB, send, rows: () => db.prepare('SELECT * FROM deliveries').all() };
}

test('rejects wrong credentials and ignores production, ping, unpaired apps and unrelated products', async () => {
  const { send, rows } = fixture();
  assert.equal(await send({}, 'Bearer ' + randomUUID()), 401);
  assert.equal(await send({ type: 'TEST' }), 200);
  for (const change of [{ environment: 'PRODUCTION' }, { store: 'TEST_STORE' }, { app_id: 'appdf50e5b4d8' },
    { type: 'RENEWAL' }, { product_id: 'flueai_plantao_120' }, { is_family_share: true }]) {
    assert.equal(await send(change), 204);
  }
  for (const change of [{ id: '' }, { transaction_id: null }, { quantity: 2 }, { event_timestamp_ms: -1 }]) {
    assert.equal(await send(change), 400);
  }
  assert.deepEqual(rows(), []);
});

for (const [store, app_id] of [['APP_STORE', 'appbb327193cd'], ['PLAY_STORE', 'appdf50e5b4d8']]) {
  for (const minutes of [20, 60]) {
    test(store + ' ' + minutes + ' deduplicates deliveries, correlates refunds and expires old data', async () => {
      const { send, rows, db, DB } = fixture();
      const item = { store, app_id, product_id: 'flueai_plantao_' + minutes };
      assert.equal(await send(item), 200);
      assert.equal(await send(item), 200);
      assert.equal(rows().length, 1);
      assert.equal(await send({ ...item, type: 'CANCELLATION', id: 'refund' }), 200);
      assert.equal(await send({ ...item, id: 'repurchase', transaction_id: 'another-order' }), 200);
      const data = rows();
      assert.equal(data.length, 3);
      assert.equal(data[0].minutes, minutes);
      assert.equal(data[1].order_hash, data[0].order_hash);
      assert.notEqual(data[2].order_hash, data[0].order_hash);
      assert.doesNotMatch(JSON.stringify(data), /fixture|private-user|another-order/);
      assert.equal(await send({ ...item, type: 'REFUND_REVERSED', id: 'reversed' }), store === 'APP_STORE' ? 200 : 204);
      db.exec("UPDATE deliveries SET received=0 WHERE kind='CANCELLATION'");
      await worker.scheduled({}, { DB });
      assert.equal(rows().length, store === 'APP_STORE' ? 3 : 2);
      db.close();
      assert.equal(await send(item), 503);
    });
  }
}
