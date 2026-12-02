import React from "react";

export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidCatch(error, info) {
    // Keep a console trace for local debugging.
    console.error("React render crash:", error, info);
  }

  render() {
    if (!this.state.hasError) return this.props.children;
    return (
      <main className="main">
        <section className="panel" role="alert">
          <h1>Unable to open your desk</h1>
          <p>Reload the page to try again.</p>
          <button onClick={() => window.location.reload()}>
            Reload Medibot
          </button>
        </section>
      </main>
    );
  }
}
