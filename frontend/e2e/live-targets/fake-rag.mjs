// A tiny deterministic "black-box RAG" for the live registered-target smoke (mirrors tests/support/fake_rag.py).
// The right document is returned at rank i % 4, so it is only retrieved when top_k > i % 4.
import { createServer } from "node:http";

const port = Number(process.env.FAKE_RAG_PORT ?? 8781);
const N = 60;

const server = createServer((req, res) => {
  const send = (status, body) => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  };
  if (req.method === "GET" && req.url === "/api/health") return send(200, { status: "ok" });
  if (req.method === "POST" && req.url === "/api/v1/query") {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      try {
        const body = JSON.parse(raw);
        const m = /clause (\d+)/.exec(body.input.question);
        const i = m ? Number(m[1]) % N : 0;
        const k = Math.max(1, Number(body.options?.k ?? 1));
        const hit = i % 4 < k;
        const sources = Array.from({ length: k }, (_, j) => ({ doc: j === i % 4 ? `doc-${i}` : `doc-${(i + 1 + j) % N}`, content: `text ${j}`, sim: 1 - j / 10 }));
        send(200, {
          data: { answer: hit ? `answer ${i}` : "I do not know", sources, citations: hit ? [`doc-${i}`] : [], abstained: !hit },
          meta: { latency_ms: 20 + 10 * k, usage: { in: 100 + 60 * k, out: 20 } },
        });
      } catch {
        send(400, { error: "bad request" });
      }
    });
    return;
  }
  send(404, { error: "nope" });
});
server.listen(port, "127.0.0.1", () => console.log(`fake rag listening on ${port}`));
