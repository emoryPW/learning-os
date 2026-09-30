/**
 * Friendly, precise names for the API types.
 *
 * `types.ts` is generated from the backend OpenAPI document. Where the backend declares a value as a plain
 * `string` (category, block kind, status ...) or leaves a response untyped (template, prompt, backup export),
 * the narrowed types below say what the backend actually sends (ARCHITECTURE.md sections 2, 3 and 5).
 * Everything here is type-level except the small constant tables at the top.
 */
import type { components } from './types';

type S = components['schemas'];

// ---------------------------------------------------------------------------------------------
// Closed vocabularies (mirrors backend/app/constants.py)
// ---------------------------------------------------------------------------------------------

export const CATEGORY_KEYS = [
  'coding',
  'coursework',
  'engineering',
  'open_source',
  'personal_project',
  'ai_application',
  'resume_website',
  'job_search',
  'interview_soft_skills',
  'review',
] as const;
export type Category = (typeof CATEGORY_KEYS)[number];

export const EFFORT_LEVEL_KEYS = ['deep', 'normal', 'low', 'rest'] as const;
export type EffortLevelKey = (typeof EFFORT_LEVEL_KEYS)[number];

export const BLOCK_KINDS = ['work', 'class', 'break', 'flex'] as const;
export type BlockKind = (typeof BLOCK_KINDS)[number];

/** `cancelled` blocks are normally filtered out by the backend; the value exists for history views. */
export const BLOCK_STATUSES = ['planned', 'done', 'partial', 'skipped', 'cancelled'] as const;
export type BlockStatus = (typeof BLOCK_STATUSES)[number];
/** Statuses a user may set on a block (POST /plan/blocks/{id}/status). */
export type SettableBlockStatus = Exclude<BlockStatus, 'cancelled'>;

export type BlockDepth = 'deep' | 'regular';
export type DayType = 'focus' | 'class' | 'recovery';
export type BlockOrigin = 'template' | 'custom';
export type RecordSource = 'timer' | 'manual';
export type TimerStatus = S['TimerOut']['status'];
export type ProposalStatus = 'pending' | 'applied' | 'rejected';
export type ProposalValidity = 'valid' | 'invalid' | 'stale';
export type PlanChangeSource = 'seed' | 'manual' | 'proposal' | 'undo' | 'settings' | 'stable_phase' | 'restore';
export type ProposalSource = 'api' | 'cli' | 'ui';
export type BlockLockedReason = 'protected_course' | 'rest_time' | 'flex_capacity' | 'has_history';

// ---------------------------------------------------------------------------------------------
// Session / status
// ---------------------------------------------------------------------------------------------

/** GET /session as the backend sends it. Without a login only `demo` and `app_version` are filled. */
export type SessionState = S['SessionOut'];
/** What pages read through useSession(): they only render behind the login gate, so `authenticated` is implied. */
export type SessionInfo = Omit<SessionState, 'authenticated'>;
export type PlanStatus = S['PlanStatusOut'];
export type CourseRange = S['CourseRangeOut'];
export type InitPlanBody = S['InitBody'];
export type InitPlanResult = S['InitOut'];
export type CourseRangeBody = S['CourseRangeBody'];
export type ExtendPlanResult = S['ExtendOut'];

// ---------------------------------------------------------------------------------------------
// Plan blocks, days, weeks
// ---------------------------------------------------------------------------------------------

type NarrowBlock<T> = Omit<T, 'kind' | 'status' | 'category' | 'depth'> & {
  kind: BlockKind;
  status: BlockStatus;
  category: Category | null;
  depth: BlockDepth | null;
};

/** One dated plan block as returned by /plan/days, /plan/weeks and set-status/annotations. */
export type PlanBlock = NarrowBlock<S['BlockOut']>;
export type PlanDay = Omit<S['DayOut'], 'blocks' | 'day_type'> & { blocks: PlanBlock[]; day_type: DayType };
export type PlanDayTotals = S['DayTotals'];
export type PlanWeek = Omit<S['WeekOut'], 'days'> & { days: PlanDay[] };
export type WeekTotals = S['WeekTotals'];
export type GroupTotals = S['GroupTotals'];

/** A block inside the composite /today response (adds actual time and effort per block). */
export type TodayBlock = NarrowBlock<S['TodayBlockOut']>;
export type TodayView = Omit<S['TodayOut'], 'blocks' | 'day_type'> & { blocks: TodayBlock[]; day_type: DayType };
export type TodayTotals = S['TodayTotalsOut'];
export type DayLog = S['DayLogOut'];
export type DayLogInput = S['DayLogIn'];

// ---------------------------------------------------------------------------------------------
// Plan template (GET /plan/template is untyped in OpenAPI; this is the real shape)
// ---------------------------------------------------------------------------------------------

export interface TemplateBlock {
  slot_key: string;
  weekday: number;
  weekday_label: string;
  start_time: string;
  end_time: string;
  kind: BlockKind;
  title: string;
  category: Category | null;
  definition_of_done: string | null;
  depth: BlockDepth | null;
  protected: boolean;
  course_code: string | null;
  location: string | null;
  note: string | null;
  sort: number;
  duration_minutes: number;
}

export interface TemplateTotals {
  work_minutes: number;
  class_minutes: number;
  flex_minutes: number;
  break_minutes: number;
  by_group: Record<string, GroupTotals>;
  target_total_minutes: number;
  matches_budget: boolean;
}

export interface TemplateSet {
  id: string;
  effective_from: string;
  active: boolean;
  budget: Record<string, number>;
  timezone: string;
  label: string | null;
  created_version: number;
  created_at: string;
  blocks: TemplateBlock[];
  totals: TemplateTotals;
}

export interface PlanTemplate {
  resolved_for: string;
  active_set_id: string | null;
  sets: TemplateSet[];
}

// ---------------------------------------------------------------------------------------------
// Plan operations (identical JSON for the UI, the local API and AI proposals)
// ---------------------------------------------------------------------------------------------

export interface BlockChanges {
  title?: string;
  category?: Category;
  definition_of_done?: string;
  depth?: BlockDepth;
  date?: string;
  start_time?: string;
  end_time?: string;
}

export interface AddBlockOp {
  op: 'add_block';
  date: string;
  start_time: string;
  end_time: string;
  title: string;
  category: Category;
  definition_of_done?: string | null;
  depth?: BlockDepth | null;
  /** Optional for the browser endpoint: the batch `reason` fills it in. Required in AI proposals. */
  reason?: string;
}

export interface UpdateBlockOp {
  op: 'update_block';
  block_id: string;
  changes: BlockChanges;
  reason?: string;
}

export interface CancelBlockOp {
  op: 'cancel_block';
  block_id: string;
  reason?: string;
}

export interface TemplateSlotFields {
  title?: string;
  category?: Category;
  definition_of_done?: string;
  depth?: BlockDepth;
  start_time?: string;
  end_time?: string;
}

export type TemplateChange =
  | { slot_key: string; set: TemplateSlotFields }
  | {
      add: {
        slot_key: string;
        weekday: number;
        start_time: string;
        end_time: string;
        kind: 'work';
        title: string;
        category: Category;
        definition_of_done?: string | null;
        depth?: BlockDepth | null;
      };
    }
  | { remove: string };

export interface UpdateTemplateOp {
  op: 'update_template';
  /** Local date strictly after today. */
  effective_from: string;
  changes: TemplateChange[];
  /** Minutes per week by budget group. */
  budget?: Record<string, number>;
  reason?: string;
}

export type PlanOperation = AddBlockOp | UpdateBlockOp | CancelBlockOp | UpdateTemplateOp;

export interface ApplyOperationsBody {
  operations: PlanOperation[];
  reason?: string;
  acknowledge_warnings?: string[];
  confirm_protected?: boolean;
  dry_run?: boolean;
  base_version?: number | null;
}

// ---------------------------------------------------------------------------------------------
// Apply results (POST /plan/operations, undo, stable phase, proposal apply)
// ---------------------------------------------------------------------------------------------

export type ApplyIssue = S['ApplyIssue'];
export type ApplyWarning = S['ApplyWarning'];
export type ApplyResult = S['ApplyResult'];
export type ChangeItem = S['ChangeItem'];
export type OperationResult = S['OperationResult'];
export type SkippedItem = S['SkippedItem'];
export type DailyLoad = S['DailyLoad'];
export type WeeklyLoad = S['WeeklyLoad'];

export type PlanVersion = S['VersionOut'];
export type PlanVersionList = S['VersionListOut'];
export type VersionChange = S['VersionChange'];

/** `details` of a `time_conflict` issue on a dated block. */
export interface BlockBrief {
  id: string;
  title: string;
  kind: BlockKind;
  date: string;
  start_time: string;
  end_time: string;
}
export interface TimeConflictDetails {
  date: string;
  blocks: [BlockBrief, BlockBrief] | BlockBrief[];
}
/** `details` of a `time_conflict` issue raised for a template edit. */
export interface TemplateConflictDetails {
  conflicts: { weekday: number; slots: unknown[] }[];
}
export interface StalePlanDetails {
  base_version?: number;
  current_version?: number;
}

// ---------------------------------------------------------------------------------------------
// Records
// ---------------------------------------------------------------------------------------------

type NarrowRecord = Omit<S['RecordOut'], 'category' | 'level'> & { category: Category; level: EffortLevelKey };
export type RecordItem = NarrowRecord;
export type RecordList = { items: RecordItem[] };
export type RecordCreatePayload = S['RecordCreate'];
export type RecordPatchPayload = S['RecordPatch'];
export type LocalPoint = S['LocalPointOut'];
export type RecordSegment = S['SegmentOut'];
export type SegmentInput = S['SegmentIn'];
export type RecordAuditRow = S['AuditRowOut'];
export type RecordAuditTrail = S['AuditTrailOut'];

/** One record that blocks a save: `details.conflicts[]` of a `record_overlap` error. */
export interface RecordConflict {
  id: string;
  title: string | null;
  category: string;
  level: string;
  start_utc: string;
  end_utc: string;
  local_start: LocalPoint;
  local_end: LocalPoint;
}

export interface AmbiguousTimeDetails {
  date: string;
  time: string;
  timezone: string;
  first_utc: string;
  second_utc: string;
}
export interface NonexistentTimeDetails {
  date: string;
  time: string;
  timezone: string;
}

// ---------------------------------------------------------------------------------------------
// Timer
// ---------------------------------------------------------------------------------------------

export type TimerOut = S['TimerOut'];
export type TimerSegment = S['TimerSegmentOut'];
export type TimerUncertain = S['UncertainOut'];
export type TimerState = S['TimerStateOut'];
export type TimerActionResult = S['TimerActionOut'];
export type TimerConfirmResult = S['TimerConfirmOut'];
export type TimerStartBody = S['TimerStart'];
export type TimerConfirmBody = S['TimerConfirm'];

// ---------------------------------------------------------------------------------------------
// Effort
// ---------------------------------------------------------------------------------------------

export type EffortSummary = Omit<S['EffortSummaryOut'], 'days'> & { days: EffortDay[] };
export type EffortDay = Omit<S['EffortDayOut'], 'day_type'> & { day_type: DayType };
export type EffortTotals = S['EffortTotalsOut'];
export type CategoryEffort = S['CategoryEffortOut'];
export type EffortDayDetail = Omit<S['EffortDayDetailOut'], 'day_type'> & { day_type: DayType };
export type EffortDetailRecord = S['DetailRecordOut'];
export type EffortDetailBlock = S['DetailBlockOut'];

export interface EffortSummaryParams {
  start: string;
  end: string;
  include_class?: boolean;
  category?: Category | null;
}

// ---------------------------------------------------------------------------------------------
// AI collaboration
// ---------------------------------------------------------------------------------------------

export type ContextDoc = S['ContextDoc'];
export type ContextExportBody = S['ContextExportBody'];
export type ContextExportResult = S['ContextExportOut'];
export type SharedFields = S['SharedFields'];
export interface AiPrompt {
  prompt: string;
  context_url: string;
  proposal_schema_url: string;
}
export type ProposalListItem = Omit<S['ProposalListItem'], 'status'> & { status: ProposalStatus };
export type ProposalList = { current_plan_version: number; items: ProposalListItem[] };
export type ProposalInfo = S['ProposalInfo'];
export type ProposalPreview = S['Preview'];
export type ProposalDetail = S['ProposalDetailOut'];
export type ProposalCreateResult = S['ProposalCreateOut'];
export type ProposalApplyResult = S['ApplyOut'];
export type ProposalRejectResult = S['RejectOut'];
export type ProposalRebaseResult = S['RebaseOut'];
export type PreviewOperation = S['PreviewOperation'];
export type PreviewTotals = S['PreviewTotals'];
export type ProposalApplyBody = S['ApplyBody'];
/** A proposal document as pasted or uploaded by the user (validated by the backend). */
export type ProposalDocument = Record<string, unknown>;

// ---------------------------------------------------------------------------------------------
// Settings, audit, backup
// ---------------------------------------------------------------------------------------------

export type Settings = S['SettingsOut'];
export type SettingsPatch = S['SettingsPatch'];
export type EffortLevelSetting = S['EffortLevelOut'];
export type EffortLevels = Record<string, EffortLevelSetting>;
export type TokenRotateResult = S['TokenRotateOut'];
export type AuditItem = S['AuditItem'];
export type AuditList = S['AuditOut'];

export type BackupSummary = S['BackupSummary'];
export type BackupFile = S['BackupFileItem'];
export type BackupList = S['BackupListOut'];
export type RestoreResult = S['RestoreResult'];
/** Full logical backup file: opaque to the UI, validated by the backend. */
export type BackupDocument = Record<string, unknown>;
