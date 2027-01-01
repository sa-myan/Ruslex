/** Wire types for the existing Django JSON API. Keep in sync with backend responses. */
export type Status = 'unreviewed' | 'kept' | 'hidden' | 'followup';

export interface User {
  authenticated: boolean;
  username: string | null;
  can_review: boolean;
  can_edit: boolean;
  can_query: boolean;
  can_operations?: boolean;
  public_books?: boolean;
  is_staff: boolean;
  registration_open: boolean;
  csrf_token: string;
}

export interface Tag {
  id: number;
  name: string;
  category: string;
  word_count?: number;
  sense_count?: number;
}

export interface Book {
  id: number;
  title: string;
  edition: string;
  page_count: number;
}

export interface BookPage {
  page_id: number;
  pdf_page: number;
  printed_page: number;
}

export interface BookContents {
  id: number;
  title: string;
  edition: string;
  pages: BookPage[];
}

export interface POS {
  code: string;
  label: string;
}

export interface Metadata {
  parts_of_speech: POS[];
  tag_categories: string[];
  entry_types: string[];
  aspects: string[];
  animacies: string[];
  relation_types: string[];
}

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

export interface Summary {
  id: number;
  lemma: string;
  reference_status?: 'confirmed' | 'unconfirmed' | 'none';
  identity_kind?: 'person' | 'organization' | 'title' | 'geography' | null;
  stressed_lemma?: string;
  pos: string;
  entry_type: string;
  aspect: string | null;
  animacy: string | null;
  human_status: Status;
  page_count: number;
  gloss_preview: string | null;
  tags: Tag[];
}

/** Enough information to select an entry without inventing a full Summary object. */
export type EntryReference = Pick<Summary, 'id' | 'lemma' | 'pos'> &
  Partial<Pick<Summary, 'stressed_lemma'>>;

export interface Origin {
  origin?: 'ai' | 'human' | 'source' | 'unknown';
  reviewed?: boolean;
}

export interface Example extends Origin {
  pattern_ids?: number[];
  id: number;
  sense_id: number;
  russian: string;
  english: string;
  active: number;
}

export interface Pattern extends Origin {
  id: number;
  sense_id: number;
  pattern: string;
  active: number;
}

export interface Sense extends Origin {
  id: number;
  lexeme_id: number;
  meaning: string;
  description: string;
  active: number;
  tags: Tag[];
  examples: Example[];
  patterns: Pattern[];
}

export interface Relation {
    via_spelling?: { id: number; lemma: string };
  origin?: string;
  reviewed?: boolean;
  id: number;
  source_lexeme_id: number;
  target_lexeme_id: number;
  relation_type: string;
  source_sense_id: number | null;
  target_sense_id: number | null;
  explanation?: string;
  ai_explanation?: string;
  direction: 'incoming' | 'outgoing';
  notes: string;
  other_id: number;
  other_lemma: string;
  other_pos: string;
  other_aspect: string | null;
  other_entry_type: string;
  other_sense_meaning: string | null;
}

export interface Component {
  id: number;
  expression_id: number;
  word_id: number;
  position: number;
  surface: string;
  notes: string;
  word_lemma: string;
  word_pos: string;
}

export interface ExternalLink {
  id: number;
  lexeme_id: number;
  label: string;
  url: string;
}

export interface Source {
  book_id?: number;
  page_id?: number;
  title: string;
  edition?: string;
  pdf_page: number;
  printed_page: number;
  surface: string;
  context: string;
  reading?: string;
  count?: number;
}

export interface Pronunciation {
  id: number;
  lexeme_id: number;
  stressed: string;
  source: string;
  verification: 'source_backed' | 'verified' | 'disputed';
  is_primary: boolean;
  sense_ids: number[];
}

export interface WordForm {
  form: string;
  grammemes: string;
  source: string;
  stressed?: string | null;
}

export interface ParticipleLink {
  verb_id: number;
  verb_lemma: string;
  full_participle_id: number | null;
  full_participle_lemma: string | null;
  tense: string;
  voice: string;
}

export interface ParticipleChild {
  id: number;
  lemma: string;
  pos: string;
  tense: string;
  voice: string;
}

export interface ParticipleData {
  parent: ParticipleLink | null;
  derived: ParticipleChild[];
}

export interface UsageItem {
  text: string;
  kind: string;
  use: number;
  target?: number;
}

export interface LearnerGroup {
  government?: string[];
  items?: UsageItem[];
  abbreviation?: { expansion: string; gender: string; declension: string; target?: number };
  section?: string;
  key?: string;
  uses?: {
    number: number;
    meaning: string;
    description: string;
    patterns: string[];
    examples: {russian: string; english: string}[];
    evidence: {page: number; book: number; pdf: number};
    pattern_evidence?: {pattern: string; page: number; book: number; pdf: number}[];
  }[];
  patterns?: string[];
  tags?: Record<string,string[]>;
  examples?: {russian:string; english:string}[];
  ids: number[];
  meaning: string;
  alternatives: string[];
  usage: string[];
}

export interface Entry extends Summary {
  reading_type?: string;
  learner_groups?: LearnerGroup[];
  lexical_links?: {id: number; lemma: string; pos: string; role: string; canonical: boolean}[];
  families?: {
    via_spelling?: { id: number; lemma: string };
    id: number;
    family_id: number;
    label: string;
    branch: string;
    prefix: string;
    usage_note: string;
    origin: string;
    reviewed: number;
  }[];
  constructions?: { id: number; pattern: string; meaning: string }[];
  lexical_category?: string;
  metadata?: { category: string; expansion: string; reading: string };
  participial?: ParticipleData | null;
  pronunciations: Pronunciation[];
  word_forms: WordForm[];
  notes: string;
  created_at: string;
  senses: Sense[];
  relations: Relation[];
  components: Component[];
  occurs_in: {
    id: number;
    position: number;
    surface: string;
    expression_id: number;
    expression_lemma: string;
  }[];
  external_links: ExternalLink[];
  sources: Source[];
  sources_total: number;
  source_page_count: number;
  reference_page_count: number;
  book_references: { book_id: number; title: string; edition: string; page_count: number; verified_page_count: number }[];
}

export interface RefPage {
  book_id: number;
  title: string;
  edition: string;
  page_id: number;
  pdf_page: number;
  printed_page: number;
  occurrence_count: number;
  matched_forms?: string;
  derived_only: number;
}

export interface ReviewNext {
  word: Pick<Entry, 'id' | 'lemma' | 'pos' | 'human_status'> | null;
  total: number;
  sources: Source[];
}

export interface Stats {
  counts: Record<string, number>;
  entry_types: Record<string, number>;
  word_status: Record<string, number>;
  review_status: Record<string, number>;
}

export interface Construction extends Origin {
  id: number;
  pattern: string;
  meaning: string;
  grammar: string;
  human_status: Status;
  notes: string;
  examples: ({ russian: string; english: string } & Origin)[];
  sources: {
    page_id: number;
    title: string;
    edition: string;
    pdf_page: number;
    printed_page: number;
    surface: string;
    context?: string;
  }[];
  expressions: { id: number; lemma: string; evidence: string }[];
}
export interface ConstructionReviewNext {
  installed: boolean;
  item: Construction | null;
  total: number;
}
export interface ConstructionPage extends Page<Construction> {
  installed: boolean;
}

export interface SenseCleanupItem {
  sense_id: number;
  lexeme_id: number;
  source_lexeme_id: number | null;
  source_sense_id: number | null;
  lemma: string;
  pos: string;
  status: 'pending' | 'deferred' | 'kept' | 'merged' | 'rejected';
  notes: string;
  merge_target_id: number | null;
  suggested_action: string;
  suggested_target_id: number | null;
  suggested_reason: string;
  suggested_model: string;
  candidate: Sense;
  existing_senses: Sense[];
  mergeable_ids: number[];
  sources: Source[];
}
export interface SenseCleanupResponse {
  installed: boolean;
  item: SenseCleanupItem | null;
  total: number;
  counts: Partial<Record<SenseCleanupItem['status'], number>>;
}

export interface WordFamily {
  origin?: string;
  model?: string;
  id: number;
  family_key: string;
  label: string;
  description: string;
  member_count?: number;
  revision?: string;
}
export interface FamilyMember {
  id: number;
  family_id: number;
  lexeme_id: number;
  branch: string;
  prefix: string;
  usage_note: string;
  origin: string;
  model: string;
  reviewed: number;
  revision: string;
  lemma: string;
  pos: string;
  aspect: string | null;
  senses: { id: number; meaning: string }[];
}
export interface FamilyDetail extends WordFamily {
  members: FamilyMember[];
  relations: {
    id: number;
    source_lexeme_id: number;
    target_lexeme_id: number;
    relation_type: string;
    origin?: string;
    reviewed?: boolean;
    source_lemma: string;
    target_lemma: string;
  }[];
}
