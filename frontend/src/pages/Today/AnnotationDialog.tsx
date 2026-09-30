import { useId, useState, type FormEvent } from 'react';
import { isApiError, useSetAnnotations, type TodayBlock } from '../../api';
import { Button, Dialog, ErrorNotice, Input, Textarea } from '../../components/ui';

export interface AnnotationDialogProps {
  block: TodayBlock | null;
  onClose: () => void;
}

/** Private note and optional output link of a block. Allowed on protected classes too; it never records time. */
export function AnnotationDialog({ block, onClose }: AnnotationDialogProps) {
  if (!block) return null;
  return <AnnotationForm key={block.id} block={block} onClose={onClose} />;
}

function AnnotationForm({ block, onClose }: { block: TodayBlock; onClose: () => void }) {
  const formId = useId();
  const [note, setNote] = useState(block.note ?? '');
  const [link, setLink] = useState(block.output_link ?? '');
  const save = useSetAnnotations();
  const err = save.error;
  const linkError = isApiError(err) && err.details?.field === 'output_link' ? `${err.message} ${err.hint ?? ''}`.trim() : undefined;

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const vars: { blockId: string; note?: string; output_link?: string } = { blockId: block.id };
    if (note.trim() !== (block.note ?? '')) vars.note = note.trim();
    if (link.trim() !== (block.output_link ?? '')) vars.output_link = link.trim();
    if (vars.note === undefined && vars.output_link === undefined) {
      onClose();
      return;
    }
    try {
      await save.mutateAsync(vars);
      onClose();
    } catch {
      /* shown below */
    }
  }

  return (
    <Dialog
      open
      onClose={onClose}
      title={`备注与产出：${block.title}`}
      description="备注是私人内容，默认不导出给 AI。留空即清除。"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={save.isPending}>
            取消
          </Button>
          <Button variant="primary" type="submit" form={formId} loading={save.isPending}>
            保存
          </Button>
        </>
      }
    >
      <form id={formId} className="today-form" onSubmit={onSubmit} noValidate>
        <Textarea label="备注" rows={3} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
        <Input
          label="产出链接（可选）"
          type="url"
          inputMode="url"
          placeholder="https://…"
          value={link}
          onChange={(e) => setLink(e.target.value)}
          error={linkError}
        />
        {save.isError && !linkError && <ErrorNotice error={save.error} title="没有保存" />}
      </form>
    </Dialog>
  );
}
