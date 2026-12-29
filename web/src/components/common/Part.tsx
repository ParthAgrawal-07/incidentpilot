"use client";

import { Component, type ReactNode } from "react";

import { report } from "@/lib/errors";

interface PartProps {
  /** What is missing when it breaks, e.g. "The timeline". */
  name: string;
  children: ReactNode;
}

/** One part of a page. When it breaks, the rest of the page stays and this part can be tried again. */
export class Part extends Component<PartProps, { broken: boolean }> {
  override state = { broken: false };

  static getDerivedStateFromError() {
    return { broken: true };
  }

  override componentDidCatch(error: unknown) {
    report(error);
  }

  override render() {
    if (!this.state.broken) return this.props.children;
    return (
      <section role="alert">
        <p>{this.props.name} could not be shown. The rest of the page still works.</p>
        <button type="button" className="link" onClick={() => this.setState({ broken: false })}>
          Try again
        </button>
      </section>
    );
  }
}
