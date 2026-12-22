const hash = async (text) => {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
};

const prefix = (id) => {
  if (!/^[a-zA-Z0-9_-]+$/.test(id)) throw Error("Invalid script");
  return "script-reviews/" + id;
};

async function file(path, data) {
  const text = JSON.stringify(data);
  return {
    path,
    text,
    sha256: await hash(text),
    contentType: "application/json",
    size: new TextEncoder().encode(text).length
  };
}

export async function variants(text) {
  const parts = text
    .replace(/\r\n?/g, "\n")
    .trim()
    .replace(/^={5,}[ \t]*\n\d+\.\s+([^\n]+)\n={5,}[ \t]*$/gm, "---\n## $1")
    .split(/^[ \t]*-{3,}[ \t]*$/m)
    .map((s) => s.trim())
    .filter(Boolean);
  return Promise.all(
    parts.map(async (raw, i) => {
      const header = raw.match(/^(?:##\s+|(?:[A-Z]|\d+)[. ):]*[—–-]\s+)([^\n]+)\n+/);
      const body = header ? raw.slice(header[0].length).trim() : raw;
      const letter = String.fromCharCode(65 + i);
      return {
        letter,
        name: header?.[1]?.trim() || (parts.length === 1 ? "Script" : "Version " + letter),
        body,
        id: await hash(letter + "\n" + body),
        paragraphs: body.split(/\n[ \t]*\n+/)
      };
    })
  );
}

export async function snapshot(script) {
  return file(prefix(script.id) + "/draft-" + (await hash(script.text)) + ".json", {
    kind: "draft",
    text: script.text,
    at: script.updatedAt
  });
}

export async function readReviews(call, id) {
  const root = prefix(id);
  const index = await call("query", "files:textIndex", { prefix: root });
  const drafts = [],
    feedback = [];
  const paths = index.map((row) => row.path).filter((p) => p.startsWith(root + "/"));
  while (paths.length) {
    const rows = await call("query", "files:texts", { paths: paths.splice(0, 12) });
    for (const row of rows) {
      let data;
      try {
        data = JSON.parse(row.text);
      } catch {
        continue;
      }
      if (!data || !Number.isFinite(data.at)) continue;
      if (data.kind === "draft" && typeof data.text === "string") drafts.push(data);
      if (
        ["vote", "note"].includes(data.kind) &&
        typeof data.value === "string" &&
        typeof data.variant === "string"
      )
        feedback.push({ ...data, path: row.path });
    }
  }
  return {
    drafts: drafts.sort((a, b) => b.at - a.at),
    feedback: feedback.sort((a, b) => a.at - b.at)
  };
}

export function selectedQuote(paragraphs, { first, start, last, end }) {
  if (
    ![first, start, last, end].every(Number.isInteger) ||
    first < 0 ||
    last < first ||
    last >= paragraphs.length ||
    start < 0 ||
    start >= paragraphs[first].length ||
    end < 1 ||
    end > paragraphs[last].length ||
    (first === last && end <= start)
  )
    throw Error("Invalid selection");
  const quote = paragraphs
    .slice(first, last + 1)
    .map((p, i) => p.slice(i === 0 ? start : 0, i + first === last ? end : undefined))
    .join("\n\n");
  if (!quote.trim()) throw Error("Empty selection");
  return quote;
}

export async function saveReview(call, script, input) {
  const root = prefix(script.id);
  const v = (await variants(script.text)).find((v) => v.id === input.variant);
  if (!v) throw Error("Draft changed");
  if (input.kind === "remove") {
    if (
      !input.path.startsWith(root + "/note-" + v.id + "-") ||
      !/\/note-[a-f0-9-]+\.json$/.test(input.path)
    )
      throw Error("Invalid note");
    return call("mutation", "files:remove", { paths: [input.path] });
  }
  const vote = input.kind === "vote";
  const value = input.value.trim();
  const passage = vote ? null : (input.passage ?? null);
  const line = passage?.last ?? input.line ?? null;
  if (
    vote
      ? !["Would film", "Interesting", "Pass", ""].includes(value)
      : input.kind !== "note" ||
        !value ||
        value.length > 6000 ||
        (line !== null && (!Number.isInteger(line) || !v.paragraphs[line]))
  )
    throw Error("Invalid feedback");
  const path =
    root + (vote ? "/vote-" + v.id : "/note-" + v.id + "-" + crypto.randomUUID()) + ".json";
  const entry = await file(path, {
    kind: input.kind,
    variant: v.id,
    letter: v.letter,
    name: v.name,
    line,
    passage,
    quote: passage
      ? selectedQuote(v.paragraphs, passage)
      : line === null
        ? null
        : v.paragraphs[line],
    hook: v.paragraphs[0],
    value,
    at: Date.now()
  });
  return call("mutation", "files:commit", { files: [await snapshot(script), entry] });
}

export async function summary(script, review) {
  const seen = new Set();
  const lines = [];
  const drafts = [{ text: script.text }, ...review.drafts.filter((d) => d.text !== script.text)];
  for (const [i, d] of drafts.entries()) {
    for (const v of await variants(d.text)) {
      if (seen.has(v.id)) continue;
      seen.add(v.id);
      const items = review.feedback.filter((f) => f.variant === v.id && f.value);
      if (!items.length) continue;
      lines.push(
        (i ? "Earlier draft " + (drafts.length - i) : "Current") +
          " · " +
          v.letter +
          " — " +
          v.name,
        v.paragraphs[0]
      );
      for (const item of items)
        lines.push(
          item.kind === "vote"
            ? "[" + item.value + "]"
            : (item.quote ? "“" + item.quote + "” → " : "") + item.value
        );
      lines.push("");
    }
  }
  return lines.length ? [script.title, ...lines].join("\n").trim() : "";
}
