"use client";

interface OwnKeyProps {
  open: boolean;
  value: string;
  onOpen: (open: boolean) => void;
  onChange: (value: string) => void;
}

export function OwnKey({ open, value, onOpen, onChange }: OwnKeyProps) {
  return (
    <details className="own-key" open={open} onToggle={(event) => onOpen(event.currentTarget.open)}>
      <summary>Use your own Groq key</summary>
      <label htmlFor="groq-key">Groq API key</label>
      <input
        id="groq-key"
        type="password"
        autoComplete="off"
        spellCheck={false}
        placeholder="gsk_…"
        aria-describedby="key-help"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <p id="key-help">
        With your key, the demo does not count towards our daily limit. Groq may charge you for it. We
        keep the key encrypted on our server for this one investigation, then delete it. You can{" "}
        <a href="https://console.groq.com/keys" target="_blank" rel="noopener">
          create a key just for this
        </a>{" "}
        and remove it afterwards.
      </p>
    </details>
  );
}
