import assert from "node:assert/strict";
import test from "node:test";
import { eventParser, readEvents } from "./event-stream.ts";

const TEXT = 'event: text\ndata: {"delta":"Giá\\n220"}\n\n: waiting\n\nevent: done\ndata: {"message":null}\n\n';
const EVENTS = [
  { event: "text", data: { delta: "Giá\n220" } },
  { event: "done", data: { message: null } },
];

test("events arrive whole, however the text is cut", () => {
  for (const size of [1, 3, 7, 1000]) {
    const parse = eventParser();
    const found = [];
    for (let i = 0; i < TEXT.length; i += size) found.push(...parse(TEXT.slice(i, i + size)));
    assert.deepEqual(found, EVENTS);
  }
});

test("letters that are cut between two chunks stay readable", async () => {
  const bytes = new TextEncoder().encode(TEXT);
  const body = new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  });
  const found = [];
  for await (const event of readEvents(body)) found.push(event);
  assert.deepEqual(found, EVENTS);
});
