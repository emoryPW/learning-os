/** Public surface of the API layer: `import { useToday, useCreateRecord, type PlanBlock } from '../../api'`. */
export * from './client';
export {
  createQueryClient,
  DAY_LOG_DEPENDENT_KEYS,
  EVERYTHING_KEYS,
  PLAN_DEPENDENT_KEYS,
  qk,
  RECORD_DEPENDENT_KEYS,
  useApiMutation,
  useApiQuery,
  useSession,
  useTimezone,
  type ApiMutationConfig,
  type ApiQueryOptions,
} from './hooks';
export * from './models';
export { dropUserData, loggedOutSession, markLoggedOut, useLogin, useLogout } from './session';
export * from './plan';
export * from './today';
export * from './records';
export * from './timer';
export * from './effort';
export * from './ai';
export * from './settings';
export * from './backup';
export { estimateServerNowMs, getServerOffsetMs, noteServerNow } from './serverClock';
