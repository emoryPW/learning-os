/** Reading user-chosen files as text. The content is only ever passed to `parseJsonText`, never executed. */
import { ApiError, parseJsonText, type JsonParseResult } from '../../api';
import { formatBytes, isPlainObject } from './format';

export function readFileText(file: File): Promise<string> {
  if (typeof file.text === 'function') return file.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => reject(reader.error ?? new Error('读取文件失败'));
    reader.readAsText(file);
  });
}

function fail(code: string, message: string, hint: string): JsonParseResult {
  return { ok: false, error: new ApiError({ status: 0, code, message, hint }) };
}

/**
 * AI chats usually wrap JSON in a Markdown code fence. When the whole input is exactly one fenced block, take its
 * content; anything else is left as-is so parse errors still point at the real text.
 */
export function stripCodeFence(text: string): string {
  const m = /^\s*```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n?\s*```\s*$/.exec(text);
  return m?.[1] ?? text;
}

/** Parses JSON text into a top-level object, with a size limit. */
export function parseJsonObject(text: string, opts: { maxBytes: number; label: string }): JsonParseResult {
  const parsed = parseJsonText(stripCodeFence(text), opts);
  if (!parsed.ok) return parsed;
  if (!isPlainObject(parsed.value)) {
    return fail(
      'json_not_object',
      `${opts.label} 的最外层必须是一个对象（以 { 开头、以 } 结尾），而不是数组、文字或数字。`,
      `请粘贴或选择完整的 ${opts.label}。`,
    );
  }
  return parsed;
}

/** Size check before reading a file at all, so a wrong multi-megabyte file is rejected immediately. */
export function checkFileSize(file: File, maxBytes: number, label: string): JsonParseResult | null {
  if (file.size <= maxBytes) return null;
  return fail(
    'json_too_large',
    `${label}「${file.name}」太大（${formatBytes(file.size)}，上限 ${formatBytes(maxBytes)}）。`,
    '请确认选择的是正确的文件。',
  );
}
