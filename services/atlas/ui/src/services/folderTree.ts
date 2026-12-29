import { FOLDER_TEMPLATE } from './folderTemplate';

/* The Data Register's folder structure (release 414), as the screens use it.
 *
 *   Customer Provided Info   Company Record · Business Data / FY27, FY26 …
 *   Evam Intelligence        VOX · PULSE · Probe · ScoreMe · … · Cipher (CAM, IRG, Chitti)
 *   Evam Workings            FY27 / Lending – Nov 2026 / Analyst Workings …
 *   To be sorted             what mail and Drive brought that nothing could place
 *
 * The structure itself is the Register's (folderTemplate.ts is generated from it). WHERE
 * each document is comes from the Register too (GET /entities/{id}/documents/places): the
 * year, the person and the deal are read there, not here. This file only draws the tree. */

export interface RowDef { k: string; n: string; req: boolean }
export interface LeafDef {
  code: string; title: string; examples: string; by: 'fy' | 'person' | 'product' | null; rows: RowDef[];
  /** The fixed part of where it is: ["Customer Provided Info", "Business Data", "Operational Data", "Bank Statements"]. */
  where: string[];
  top: 'cpi' | 'intel' | 'work';
  /** Evam Workings: the kind of deal it belongs to ("Lending"). */
  kind?: string;
}
/** Where the Register says a document is. */
export interface Place {
  top: string; leaf: string; row?: string | null; path: string[];
  fy?: string | null; fy_from?: 'set' | 'period' | 'page' | 'received' | string;
  person?: string | null; product?: { kind: string; id: string | null };
}
/** A lending line, syndication or asset sale of the company: a folder under Evam Workings. */
export interface ProductRef { kind: string; id: string; title: string; fy: string | null }
export interface FolderNode {
  key: string; title: string; path: string[]; children: FolderNode[];
  /** Set when files can be put in it: the folder code an upload carries. */
  section?: string;
  leaf?: LeafDef;
  fy?: string; person?: string; productId?: string;
  /** To be sorted: the two holding folders. */
  holding?: boolean;
}

const T: any = FOLDER_TEMPLATE;
export const KEY_SEP = '\n';
export const keyOf = (path: string[]) => path.join(KEY_SEP);
export const TOP = {
  cpi: T.tops[0].title as string, intel: T.tops[1].title as string, work: T.tops[2].title as string,
  unsorted: T.unsorted.title as string, other: T.other.title as string,
};
const RECORD = T.tops[0].children[0];
const DATA = T.tops[0].children[1];
export const UNSORTED: { code: string; title: string }[] = T.unsorted.children;
export const NO_YEAR = 'Year not known';

/* ------------------------------------------------------------------ the folders, flat */
export const LEAVES: Record<string, LeafDef> = {};
const walk = (items: any[], where: string[], top: LeafDef['top'], kind?: string) => {
  items.forEach((it) => {
    if (it.children) walk(it.children, [...where, it.title], top, kind);
    else LEAVES[it.code] = { code: it.code, title: it.title, examples: it.examples || '', by: it.by ?? null,
      rows: it.rows || [], where: [...where, it.title], top, kind };
  });
};
walk(RECORD.children, [TOP.cpi, RECORD.title], 'cpi');
walk(DATA.children, [TOP.cpi, DATA.title], 'cpi');
walk(T.tops[1].children, [TOP.intel], 'intel');
(T.tops[2].products as any[]).forEach((p) => walk(p.children, [TOP.work, p.title], 'work', p.kind));

export const PRODUCT_KINDS: { kind: string; title: string }[] = (T.tops[2].products as any[]).map((p) => ({ kind: p.kind, title: p.title }));
export const ROW_NAME: Record<string, string> = {};
export const ROW_LEAF: Record<string, string> = {};
export const REQUIRED_ROWS = new Set<string>();
Object.values(LEAVES).forEach((l) => l.rows.forEach((r) => {
  ROW_NAME[r.k] = r.n; ROW_LEAF[r.k] = l.code; if (r.req) REQUIRED_ROWS.add(r.k);
}));
const OLD: Record<string, string> = T.old;

export const rowOf = (slot?: string | null): string | undefined => {
  const base = String(slot || '').split('~')[0];
  return ROW_LEAF[base] ? base : undefined;
};
export const rowName = (row?: string | null) => (row ? ROW_NAME[row] || '' : '');

/** The folder of the structure a stored (folder code, slot) is in; none for a holding
 *  folder or one a person made. */
export function leafCode(section?: string | null, slot?: string | null): string | undefined {
  const sec = String(section || '').trim();
  if (LEAVES[sec]) return sec;
  if (UNSORTED.some((u) => u.code === sec)) return undefined;
  const row = rowOf(slot);
  return row ? ROW_LEAF[row] : OLD[sec.toLowerCase()];
}

/** Where a document is by its stored folder code and slot alone — for lists that span
 *  companies (search, the review queue), where the year and the deal are not known. */
export function staticWhere(section?: string | null, slot?: string | null): string[] {
  const sec = String(section || '').trim();
  const code = leafCode(section, slot);
  if (code) return LEAVES[code].where;
  const loose = UNSORTED.find((u) => u.code === sec);
  if (loose) return [TOP.unsorted, loose.title];
  return sec ? [TOP.other, sec] : [TOP.unsorted, UNSORTED[UNSORTED.length - 1].title];
}
/** "Business Data › Operational Data › Bank Statements" (the top folder left out). */
export const whereText = (section?: string | null, slot?: string | null) => {
  const w = staticWhere(section, slot);
  return (w.length > 2 ? w.slice(1) : w).join(' › ');
};

/* ------------------------------------------------------------------ the years */
/** The financial year (April to March) a date falls in, as "FY27". */
export const fyOf = (d: Date) => `FY${String((d.getMonth() >= 3 ? d.getFullYear() + 1 : d.getFullYear()) % 100).padStart(2, '0')}`;
const fyNum = (fy: string) => Number(fy.replace(/\D/g, '')) || 0;
/** This financial year and the three before it, and any other year that holds something. */
export function fyList(today: Date, also: (string | null | undefined)[] = []): string[] {
  const now = fyNum(fyOf(today));
  const set = new Set<string>([0, 1, 2, 3].map((i) => `FY${String(now - i).padStart(2, '0')}`));
  also.forEach((f) => { if (f && /^FY\d{2}$/.test(f)) set.add(f); });
  return [...set].sort((a, b) => fyNum(b) - fyNum(a));
}

/* ------------------------------------------------------------------ the tree */
export interface Tree { roots: FolderNode[]; nodes: Record<string, FolderNode> }

export function buildTree(input: {
  places?: Place[]; products?: ProductRef[];
  /** Folders and people named on the screen that hold nothing yet. */
  folders?: string[]; persons?: string[]; today?: Date;
}): Tree {
  const places = input.places || [];
  const products = input.products || [];
  const today = input.today || new Date();
  const roots: FolderNode[] = [];
  const nodes: Record<string, FolderNode> = {};
  const ensure = (path: string[], init: Partial<FolderNode> = {}): FolderNode => {
    let parent: FolderNode | undefined;
    for (let i = 1; i <= path.length; i++) {
      const p = path.slice(0, i);
      const key = keyOf(p);
      let n = nodes[key];
      if (!n) {
        n = { key, title: p[i - 1], path: p, children: [], ...(i === path.length ? init : {}) };
        nodes[key] = n;
        if (parent) parent.children.push(n); else roots.push(n);
      }
      parent = n;
    }
    return parent!;
  };
  const leafNode = (path: string[], code: string, more: Partial<FolderNode> = {}) =>
    ensure(path, { section: code, leaf: LEAVES[code], ...more });
  /** A template branch under ``base``: its groups and its folders. */
  const branch = (items: any[], base: string[], more: Partial<FolderNode> = {}) => items.forEach((it) => {
    if (it.children) { ensure([...base, it.title]); branch(it.children, [...base, it.title], more); } else leafNode([...base, it.title], it.code, more);
  });

  // Customer Provided Info
  branch(RECORD.children, [TOP.cpi, RECORD.title]);
  const promoter = LEAVES.kyc_promoter;
  if (promoter) {
    const people = [...places.filter((p) => p.leaf === 'kyc_promoter' && p.person).map((p) => p.person as string), ...(input.persons || [])];
    [...new Set(people)].sort((a, b) => a.localeCompare(b))
      .forEach((who) => leafNode([...promoter.where, who], 'kyc_promoter', { person: who }));
  }
  const dataYears = fyList(today, places.filter((p) => LEAVES[p.leaf]?.by === 'fy').map((p) => p.fy));
  ensure([TOP.cpi, DATA.title]);
  dataYears.forEach((fy) => branch(DATA.children, [TOP.cpi, DATA.title, fy], { fy }));

  // Evam Intelligence
  branch(T.tops[1].children, [TOP.intel]);

  // Evam Workings: a year, then each deal of the company, then that deal's folders
  ensure([TOP.work]);
  const dealFolders = (base: string[], kind: string, productId?: string) => {
    const def = (T.tops[2].products as any[]).find((p) => p.kind === kind);
    ensure(base, { productId });
    (def?.children || []).forEach((l: any) => leafNode([...base, l.title], l.code, { productId }));
  };
  const workPlaces = places.filter((p) => p.top === 'work' && p.path.length >= 4);
  const workYears = [...new Set([...products.map((p) => p.fy || NO_YEAR), ...workPlaces.map((p) => p.path[1])])]
    .sort((a, b) => (a === NO_YEAR ? 1 : b === NO_YEAR ? -1 : fyNum(b) - fyNum(a)));
  workYears.forEach((fy) => {
    ensure([TOP.work, fy]);
    products.filter((p) => (p.fy || NO_YEAR) === fy).forEach((p) => dealFolders([TOP.work, fy, p.title], p.kind, p.id));
    // a working whose deal is not on the list (none started yet): its folder still shows
    workPlaces.filter((p) => p.path[1] === fy && !nodes[keyOf(p.path.slice(0, 3))])
      .forEach((p) => dealFolders(p.path.slice(0, 3), p.product?.kind || LEAVES[p.leaf]?.kind || '', p.product?.id || undefined));
  });

  // To be sorted, and folders people made themselves
  UNSORTED.forEach((u) => ensure([TOP.unsorted, u.title], { section: u.code, holding: true }));
  [...new Set([...places.filter((p) => p.top === 'other').map((p) => p.leaf), ...(input.folders || [])])]
    .forEach((name) => ensure([TOP.other, name], { section: name }));

  // every document's own place (a year not known, a folder not listed above)
  places.forEach((p) => {
    if (nodes[keyOf(p.path)]) return;
    if (!p.leaf) {                          // demo mode: only the folder's path is known
      const up = nodes[keyOf(p.path.slice(0, -1))];
      const last = p.path[p.path.length - 1];
      if (up?.leaf?.by === 'person') leafNode(p.path, up.leaf.code, { person: last });
      else ensure(p.path, { section: last });
      return;
    }
    const leaf = LEAVES[p.leaf];
    ensure(p.path, { section: p.leaf, leaf, fy: p.fy || undefined, person: p.person || undefined, productId: p.product?.id || undefined,
      holding: p.top === 'unsorted' });
  });
  return { roots, nodes };
}

/** How many files a folder holds, everything inside it counted. */
export function countTree<T>(tree: Tree, filesAt: (key: string) => T[], waiting: (f: T) => boolean,
  also: (n: FolderNode) => number = () => 0): Record<string, { n: number; review: number }> {
  const out: Record<string, { n: number; review: number }> = {};
  const visit = (n: FolderNode): { n: number; review: number } => {
    const own = filesAt(n.key);
    const c = { n: own.length + also(n), review: own.filter(waiting).length };
    n.children.forEach((ch) => { const x = visit(ch); c.n += x.n; c.review += x.review; });
    out[n.key] = c;
    return c;
  };
  tree.roots.forEach(visit);
  return out;
}

/** Is ``key`` the folder ``folder`` or inside it? */
export const within = (key: string, folder: string) => key === folder || key.startsWith(folder + KEY_SEP);

/** A place worked out here, when the Register did not say (an older Register, demo mode). */
export function fallbackPlace(section: string, slot: string, received?: string): Place {
  const where = staticWhere(section, slot);
  const sec = String(section || '').trim();
  const row = rowOf(slot);
  const code = leafCode(section, slot);
  const leaf = code ? LEAVES[code] : undefined;
  if (!leaf) {
    const loose = UNSORTED.find((u) => u.code === sec) || (!sec ? UNSORTED[UNSORTED.length - 1] : undefined);
    return loose ? { top: 'unsorted', leaf: loose.code, path: where } : { top: 'other', leaf: sec, path: where };
  }
  const d = received ? new Date(received) : new Date();
  const fy = fyOf(Number.isNaN(d.getTime()) ? new Date() : d);
  const path = leaf.by === 'fy' ? [where[0], where[1], fy, ...where.slice(2)] : where;
  return { top: leaf.top, leaf: leaf.code, row: row || null, path, fy: leaf.by === 'fy' ? fy : undefined, fy_from: leaf.by === 'fy' ? 'received' : undefined };
}
