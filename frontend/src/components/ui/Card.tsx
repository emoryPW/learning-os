import { useId, type HTMLAttributes, type ReactNode } from 'react';
import { cx } from './cx';

export interface CardProps extends Omit<HTMLAttributes<HTMLElement>, 'title'> {
  title?: ReactNode;
  headingLevel?: 2 | 3 | 4;
  actions?: ReactNode;
}

export function Card({ title, headingLevel = 2, actions, className, children, ...rest }: CardProps) {
  const headingId = useId();
  const Heading = `h${headingLevel}` as const;
  return (
    <section className={cx('card', className)} aria-labelledby={title ? headingId : undefined} {...rest}>
      {(title || actions) && (
        <header className="card-header">
          {title ? (
            <Heading id={headingId} className="card-title">
              {title}
            </Heading>
          ) : (
            <span />
          )}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}
