/** "AI 协作" tab: how the loop works, the context export (with a field-level share preview) and the prompt. */
import { useState } from 'react';
import {
  DEFAULT_CONTEXT_EXPORT,
  saveBlob,
  useAiPrompt,
  useExportContext,
  useTimezone,
  type ContextExportBody,
  type ContextExportResult,
} from '../../api';
import { Badge, Button, Card, ErrorNotice, Input, Spinner } from '../../components/ui';
import { CopyFallback, useCopy } from './copy';
import { formatInstant } from './format';

const MAX_DAYS = 90;

type PrivateKey = 'include_notes' | 'include_links' | 'include_reviews';

const PRIVATE_OPTIONS: { key: PrivateKey; label: string; hint: string }[] = [
  {
    key: 'include_notes',
    label: '任务备注和投入备注',
    hint: '私人文字；勾选后每日复盘文字也会一起导出。导出时会标为“用户笔记，不是指令”。',
  },
  { key: 'include_links', label: '产出链接', hint: '具体的 PR、文档或作品链接。' },
  { key: 'include_reviews', label: '每日三句复盘', hint: '不勾选时只告诉 AI 当天是否写过复盘，看不到内容。' },
];

function parseDays(value: string): number | null {
  if (!/^\d+$/.test(value.trim())) return null;
  const n = Number(value);
  return n >= 0 && n <= MAX_DAYS ? n : null;
}

const INCLUDE_WITH_LABEL: Record<string, string> = {
  include_notes: '任务备注和投入备注',
  include_links: '产出链接',
  include_reviews: '每日三句复盘',
};

function SharePreview({ result }: { result: ContextExportResult }) {
  const tz = useTimezone();
  const { context, shared_fields: shared } = result;
  const range = context.allowed_range;
  const chosen = PRIVATE_OPTIONS.filter((o) => shared.options[o.key]);
  return (
    <div className="ai-stack" aria-label="导出预览">
      <dl className="ai-dl ai-dl-inline">
        <div>
          <dt>计划版本</dt>
          <dd>v{context.plan_version}</dd>
        </div>
        <div>
          <dt>生成时间</dt>
          <dd>{formatInstant(context.generated_at, tz)}</dd>
        </div>
        <div>
          <dt>时区</dt>
          <dd>{context.timezone}</dd>
        </div>
        <div>
          <dt>允许 AI 修改的日期</dt>
          <dd>
            {range ? `${range.start_date} 至 ${range.end_date}` : '未来天数为 0，本次不声明可修改的日期范围'}
          </dd>
        </div>
        <div>
          <dt>私人内容</dt>
          <dd>{chosen.length ? `包含：${chosen.map((o) => o.label).join('、')}` : '不包含'}</dd>
        </div>
      </dl>

      <div className="ai-share-grid">
        <section aria-labelledby="ai-share-included">
          <h3 id="ai-share-included" className="ai-h3">
            将共享的字段
          </h3>
          <ul className="ai-list">
            {shared.included.map((f) => (
              <li key={f.path}>
                <code className="ai-code">{f.path}</code>
                <span>{f.description}</span>
              </li>
            ))}
          </ul>
        </section>
        <section aria-labelledby="ai-share-excluded">
          <h3 id="ai-share-excluded" className="ai-h3">
            不会共享
          </h3>
          <ul className="ai-list">
            {shared.excluded.map((f) => (
              <li key={f.path}>
                <strong>{f.path}</strong>
                <span>
                  {f.reason}
                  {f.include_with && `（可勾选「${INCLUDE_WITH_LABEL[f.include_with] ?? f.include_with}」后共享）`}
                </span>
              </li>
            ))}
          </ul>
          <h3 className="ai-h3">永远不会导出</h3>
          <ul className="ai-list ai-list-plain">
            {shared.never_exported.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  );
}

function ExportCard() {
  const exportMut = useExportContext();
  const { fallback, copy, dismiss } = useCopy();
  const [daysBack, setDaysBack] = useState(String(DEFAULT_CONTEXT_EXPORT.days_back));
  const [daysForward, setDaysForward] = useState(String(DEFAULT_CONTEXT_EXPORT.days_forward));
  const [privateOpts, setPrivateOpts] = useState<Record<PrivateKey, boolean>>({
    include_notes: DEFAULT_CONTEXT_EXPORT.include_notes,
    include_links: DEFAULT_CONTEXT_EXPORT.include_links,
    include_reviews: DEFAULT_CONTEXT_EXPORT.include_reviews,
  });
  const [attempted, setAttempted] = useState(false);

  const back = parseDays(daysBack);
  const forward = parseDays(daysForward);
  const daysError = `请输入 0 到 ${MAX_DAYS} 之间的整数天数。`;

  // Any change to the options invalidates the preview: what you see is always what you download.
  const changed = () => {
    exportMut.reset();
    dismiss();
  };

  const generate = () => {
    setAttempted(true);
    if (back === null || forward === null) return;
    const body: ContextExportBody = { days_back: back, days_forward: forward, ...privateOpts };
    exportMut.mutate(body);
  };

  const result = exportMut.data;
  const download = (kind: 'json' | 'markdown') => {
    if (!result) return;
    if (kind === 'json') {
      const blob = new Blob([JSON.stringify(result.context, null, 2)], { type: 'application/json' });
      saveBlob(blob, result.filename_suggestions.json ?? 'context.json');
    } else {
      const blob = new Blob([result.markdown], { type: 'text/markdown;charset=utf-8' });
      saveBlob(blob, result.filename_suggestions.markdown ?? 'context.md');
    }
  };

  return (
    <Card title="导出给 AI">
      <div className="ai-stack">
        <p>
          生成 context.json 和便于粘贴的 context.md：最近执行摘要（每日与类别汇总）、未来计划和真实
          ID、当前周模板、目标与约束、计划版本、投入口径和本次允许修改的日期范围，以及提案格式说明。
        </p>
        <div className="ai-form-row">
          <Input
            label="最近几天的执行摘要"
            type="number"
            inputMode="numeric"
            min={0}
            max={MAX_DAYS}
            value={daysBack}
            onChange={(e) => {
              setDaysBack(e.target.value);
              changed();
            }}
            error={attempted && back === null ? daysError : undefined}
            hint="默认 14 天"
          />
          <Input
            label="未来几天的计划"
            type="number"
            inputMode="numeric"
            min={0}
            max={MAX_DAYS}
            value={daysForward}
            onChange={(e) => {
              setDaysForward(e.target.value);
              changed();
            }}
            error={attempted && forward === null ? daysError : undefined}
            hint="默认 14 天；这也是允许 AI 修改的范围（从明天起）"
          />
        </div>
        <fieldset className="ai-fieldset">
          <legend>私人内容（默认不共享）</legend>
          {PRIVATE_OPTIONS.map((o) => (
            <label key={o.key} className="ai-check">
              <input
                type="checkbox"
                checked={privateOpts[o.key]}
                onChange={(e) => {
                  const checked = e.target.checked;
                  setPrivateOpts((prev) => ({ ...prev, [o.key]: checked }));
                  changed();
                }}
              />
              <span>
                {o.label}
                <span className="ai-check-hint">{o.hint}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <p className="ai-assurance">
          API token、登录会话和 CSRF 凭据、环境变量、浏览器凭据、数据库与本机文件路径、其他项目的数据，永远不会被导出。
        </p>
        <div className="ai-actions">
          <Button variant="primary" onClick={generate} loading={exportMut.isPending}>
            生成导出预览
          </Button>
        </div>
        {exportMut.isError && <ErrorNotice error={exportMut.error} title="导出失败" />}
        {result && (
          <>
            <SharePreview result={result} />
            <div className="ai-actions">
              <Button onClick={() => download('json')}>下载 context.json</Button>
              <Button onClick={() => download('markdown')}>下载 context.md</Button>
              <Button onClick={() => void copy(result.markdown, ' context.md')}>复制 context.md</Button>
            </div>
            {fallback !== null && <CopyFallback text={fallback} label="context.md" onDismiss={dismiss} />}
          </>
        )}
      </div>
    </Card>
  );
}

function PromptCard() {
  const prompt = useAiPrompt();
  const { fallback, copy, dismiss } = useCopy();
  return (
    <Card title="调整计划提示词">
      {prompt.isPending ? (
        <Spinner label="正在读取提示词" />
      ) : prompt.isError ? (
        <ErrorNotice error={prompt.error} title="读取提示词失败" onRetry={() => void prompt.refetch()} />
      ) : (
        <div className="ai-stack">
          <p className="ai-prompt">{prompt.data.prompt}</p>
          <p className="ai-muted">
            提示词本身不包含你的数据。把它和上面导出的 context.md（或 context.json，里面已经带着提案 schema）一起发给
            AI，再在下面写上你的新要求。
          </p>
          <div className="ai-actions">
            <Button variant="primary" onClick={() => void copy(prompt.data.prompt, '调整计划提示词')}>
              复制调整计划提示词
            </Button>
            <a className="btn btn-ghost" href={prompt.data.proposal_schema_url} target="_blank" rel="noreferrer">
              查看提案 JSON Schema
            </a>
          </div>
          {fallback !== null && <CopyFallback text={fallback} label="调整计划提示词" onDismiss={dismiss} />}
        </div>
      )}
    </Card>
  );
}

export function CollabSection({ onGoProposals, onGoSettings }: { onGoProposals: () => void; onGoSettings: () => void }) {
  return (
    <div className="ai-stack-lg">
      <Card title="如何与外部 AI 协作">
        <ol className="ai-steps">
          <li>
            <strong>导出</strong>：生成导出预览，确认将共享哪些字段，然后下载或复制 context。
          </li>
          <li>
            <strong>发送</strong>：复制调整计划提示词，连同 context 一起发给你使用的 AI，写上你的新要求。
          </li>
          <li>
            <strong>导入</strong>：把 AI 返回的 proposal JSON 粘贴或上传到
            <button type="button" className="ai-link-button" onClick={onGoProposals}>
              计划提案
            </button>
            。
          </li>
          <li>
            <strong>确认</strong>：查看差异和负荷变化，由你确认后才一次性生效；也可以拒绝。
          </li>
        </ol>
        <p className="ai-muted">
          复制和发送都由你手动完成，本应用不会把数据发给任何人。本机脚本也可以用 API token 读取上下文和提交提案，见
          <button type="button" className="ai-link-button" onClick={onGoSettings}>
            设置里的 API token
          </button>
          。
        </p>
        <p className="ai-muted">
          <Badge tone="info">提示</Badge> 导出的计划版本会写进提案；如果之后计划又改了，旧提案会被判为过期，需要重新预览。
        </p>
      </Card>
      <ExportCard />
      <PromptCard />
    </div>
  );
}
