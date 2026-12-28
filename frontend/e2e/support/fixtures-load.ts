import { readFileSync } from "node:fs";
import { join } from "node:path";

const dir = join(__dirname, "..", "fixtures");
export const load = <T = Record<string, unknown>>(name: string): T => JSON.parse(readFileSync(join(dir, `${name}.json`), "utf8")) as T;
export const STUDY_ID: string = load<{ id: string }>("study").id;
export const NSGA_ID: string = load<{ id: string }>("study-nsga2").id;
