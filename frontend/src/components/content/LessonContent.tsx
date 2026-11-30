import { ReactNode } from 'react';

interface LessonContentProps {
  children: ReactNode;
  className?: string;
}

export function LessonContent({ children, className = '' }: LessonContentProps) {
  return (
    <article className={`prose-basis mx-auto max-w-reading ${className}`}>
      {children}
    </article>
  );
}
