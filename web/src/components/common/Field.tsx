import { useId, type InputHTMLAttributes, type ReactNode } from "react";

interface FieldProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "id"> {
  label: string;
  /** What is wrong with the value, said under the field and read out with it. */
  problem?: string;
  hint?: ReactNode;
}

/** A labelled input that says what is wrong with it, right where it is (ADR-0057). */
export function Field({ label, problem, hint, ...input }: FieldProps) {
  const id = useId();
  const about = [hint ? `${id}-hint` : "", problem ? `${id}-wrong` : ""].filter(Boolean).join(" ");
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        aria-invalid={problem ? true : undefined}
        aria-describedby={about || undefined}
        {...input}
      />
      {hint && <small id={`${id}-hint`}>{hint}</small>}
      {problem && (
        <p id={`${id}-wrong`} className="wrong">
          {problem}
        </p>
      )}
    </div>
  );
}
