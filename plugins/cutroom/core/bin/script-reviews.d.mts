export type Script = {
  id: string;
  title: string;
  text: string;
  project: string | null;
  updatedAt: number;
};
export type Variant = {
  id: string;
  letter: string;
  name: string;
  body: string;
  paragraphs: string[];
};
export type Passage = { first: number; start: number; last: number; end: number };
export function selectedQuote(paragraphs: string[], passage: Passage): string;
export type Input = { variant: string } & (
  | { kind: "vote" | "note"; value: string; line?: number | null; passage?: Passage | null }
  | { kind: "remove"; path: string }
);
export type Feedback = {
  variant: string;
  kind: "vote" | "note";
  path: string;
  quote: string | null;
  passage?: Passage | null;
  line: number | null;
  value: string;
  at: number;
};
export type Review = { drafts: { text: string; at: number }[]; feedback: Feedback[] };
type FileRow = { path: string; text: string; contentType: string; size: number; sha256: string };
type Call = (
  kind: "query" | "mutation",
  path: string,
  args: { prefix?: string; paths?: string[]; files?: FileRow[] }
) => Promise<unknown>;
export function variants(text: string): Promise<Variant[]>;
export function readReviews(call: Call, id: string): Promise<Review>;
export function saveReview(call: Call, script: Script, input: Input): Promise<unknown>;
export function summary(script: Script, review: Review): Promise<string>;
export function snapshot(script: Script): Promise<FileRow>;
