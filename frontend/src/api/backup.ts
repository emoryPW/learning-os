/** Logical JSON backup: download, inspect, restore. The backup never contains the API token or sessions. */
import { api, request } from './client';
import { qk, useApiQuery, type ApiQueryOptions } from './hooks';
import type { BackupDocument, BackupList, BackupSummary, RestoreResult } from './models';
import { useMutation, useQueryClient } from '@tanstack/react-query';

export const MAX_BACKUP_UPLOAD_BYTES = 5 * 1024 * 1024;

/** Lists files in `<data>/backups` (for example the automatic pre-restore backups). */
export function useBackupList(options: ApiQueryOptions<BackupList> = {}) {
  return useApiQuery<BackupList>(qk.backups(), '/backup/list', options);
}

/** Saves a Blob through a temporary link. Kept separate so tests can replace it. */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  try {
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.rel = 'noopener';
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    // Revoke on the next tick so the download has started.
    setTimeout(() => URL.revokeObjectURL(url), 1_000);
  }
}

export interface BackupDownload {
  filename: string;
  bytes: number;
}

/** GET /backup/export as a file download (a fresh full backup every time). */
export function useDownloadBackup() {
  return useMutation<BackupDownload, Error, void>({
    mutationFn: async () => {
      const { blob, filename } = await api.blob('/backup/export');
      const name = filename ?? `learning-os-backup-${new Date().toISOString().slice(0, 10)}.json`;
      saveBlob(blob, name);
      return { filename: name, bytes: blob.size };
    },
  });
}

/** Keep uploaded text verbatim: JSON.stringify would turn 3600.0 into 3600 and break the file's checksum. */
export type BackupInput = BackupDocument | string;

/** Validates a backup document and returns its summary. Modifies nothing. */
export function useInspectBackup() {
  return useMutation<BackupSummary, Error, BackupInput>({
    mutationFn: (backup) => request<BackupSummary>('POST', '/backup/inspect',
      typeof backup === 'string' ? { jsonText: backup } : { body: backup }),
  });
}

/**
 * Replaces ALL current data with the backup (the server writes a pre-restore backup first). `confirm` is the
 * literal `true`; the UI must show the inspected summary and get an explicit confirmation before calling this.
 */
export function useRestoreBackup() {
  const client = useQueryClient();
  return useMutation<RestoreResult, Error, { backup: BackupInput; confirm: true }>({
    mutationFn: (vars) => request<RestoreResult>('POST', '/backup/restore', typeof vars.backup === 'string'
      ? { jsonText: `{"backup":${vars.backup},"confirm":${JSON.stringify(vars.confirm)}}` }
      : { body: vars }),
    onSuccess: async () => { await client.invalidateQueries(); },
  });
}
