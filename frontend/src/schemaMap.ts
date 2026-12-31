const PAIR = /^([^=]+)=([^=]+)$/

/** One "ORACLE_SCHEMA = postgres_schema" a line. The server checks the names; here only what an object
 *  would lose: a line that is no pair, and the same name twice. */
export function parseMap(text: string): { map: Record<string, string>; problem: string | null } {
  const pairs: [string, string][] = []
  for (const line of text.split('\n').map((l) => l.trim()).filter(Boolean)) {
    const found = PAIR.exec(line)
    if (!found) return { map: {}, problem: `Not "ORACLE_SCHEMA = postgres_schema": ${line}` }
    const name = found[1].trim()
    if (pairs.some(([n]) => n === name)) return { map: {}, problem: `${name} is there twice: keep one line.` }
    pairs.push([name, found[2].trim()])
  }
  return { map: Object.fromEntries(pairs), problem: null }
}

export const asText = (map: Record<string, string> | null) =>
  Object.entries(map ?? {}).map(([oracle, postgres]) => `${oracle} = ${postgres}`).join('\n')
