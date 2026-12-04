import { useEffect } from "react";

export function App() {
  useEffect(() => { void import("./controller.js"); }, []);
  return (
    <>

<a className="skip" href="#transcript">Skip to the conversation</a>
<div id="page-login" hidden></div>
<div id="account-loading" className="account-loading" role="status"><span className="mark">HUSH</span><span>Opening your workspace…</span></div>
<header className="top" id="app-header" hidden>
  <span className="mark">HUSH</span>
  <div className="proj">
    <button id="proj-btn" className="ghost proj-btn" aria-haspopup="menu" aria-expanded="false" aria-label="Switch project"><span id="proj-name">Project</span> <span aria-hidden="true">▾</span></button>
    <div id="proj-menu" className="menu" role="menu" hidden></div>
  </div>
  <nav id="nav" aria-label="Pages">
    <button data-page="chat" className="on">Chat</button>
    <button data-page="memories">Memories</button>
    <button data-page="integrations">Integrations</button>
    <button data-page="system">System</button>
  </nav>
  <span className="grow"></span>
  <button id="rail-toggle" className="ghost rail-toggle" aria-label="Show conversations" aria-expanded="false">Chats</button>
  <button id="account-nav" className="ghost" aria-label="Account settings">Account</button>
  <button id="sign-out" className="ghost" aria-label="Sign out">Sign out</button>
  <button id="theme" className="ghost" aria-label="Toggle light and dark theme">Theme</button>
</header>

<main id="page-chat" className="page chat" hidden>
  <aside id="rail" className="rail" aria-label="Conversations">
    <button id="rail-close" className="ghost small rail-close" aria-label="Close conversations">Close</button>
    <button id="new-chat" className="ink wide">New chat</button>
    <div id="chat-list" className="chat-list"></div>
    <button id="clear-chats" className="ghost small">Clear all chats in this project</button>
  </aside>
  <section className="main">
    <div id="transcript" className="transcript" aria-live="polite"></div>
    <form id="composer" className="composer" autoComplete="off">
      <p className="composer-note">Your personal assistant, with memory.</p>
      <div className="box">
        <textarea id="input" rows={2} placeholder="Ask anything or share what’s on your mind…" aria-label="Message"></textarea>
        <span id="count" className="count" aria-live="polite"></span>
        <button id="send" className="ink" type="submit">Send</button>
      </div>
    </form>
  </section>
</main>

<main id="page-memories" className="page wide" hidden>
  <div className="bar">
    <h2>Memories</h2>
    <div className="chips" id="filters" role="group" aria-label="View">
      <button data-f="active" className="on">Current</button>
      <button data-f="timeline">Timeline</button>
      <button data-f="all">All versions</button>
    </div>
    <span className="grow"></span>
    <span id="counts" className="muted"></span>
    <button id="refresh" className="ghost">Refresh</button>
  </div>
  <div className="filters-row">
    <input id="mem-q" type="search" placeholder="Search memories" aria-label="Search memories" />
    <select id="mem-kind" aria-label="Filter by kind" defaultValue=""><option value="">All kinds</option><option>STATE</option><option>PREFERENCE</option><option>EVENT</option><option>PLAN</option><option>TODO</option><option>RULE</option><option>DERIVED</option></select>
    <select id="mem-who" aria-label="Filter by whose" defaultValue=""><option value="">Anyone</option><option value="user">About you</option><option value="other">Said by someone else</option></select>
  </div>
  <div id="facts"></div>
  <h3>Forget receipts</h3>
  <p className="muted">Counts only. A receipt never stores what was erased.</p>
  <div id="forgets"></div>
</main>

<main id="page-integrations" className="page wide" hidden>
  <section className="integration-page">
    <div className="integrations-heading"><div><p className="integration-kicker">YOUR WORKSPACE / CONNECTED APPS</p><h2>Bring your work together.</h2><p className="muted">Connect your applications once. Ask HUSH what you need, right from your conversation.</p></div><button id="integrations-refresh" className="ghost bordered">Refresh</button></div>
    <p id="integration-notice" role="status" hidden></p>
    <div id="integration-list" aria-live="polite"></div>
  </section>
</main>

<main id="page-account" className="page wide" hidden><div id="account-settings"></div></main>

<main id="page-system" className="page wide" hidden>
  <h2>System</h2>
  <dl id="sys" className="sys"></dl>
  <div id="index"></div>
  <h3>Delete everything</h3>
  <p className="muted">Deletes your projects, memories and conversations. Connected accounts are managed separately in Integrations. This removes live application data in the selected HUSH namespace; provider backups may remain.</p>
  <button id="reset" className="danger">Delete all projects…</button>
</main>

<aside id="drawer" className="drawer" hidden role="dialog" aria-modal="true" aria-labelledby="drawer-title">
  <div className="drawer-head"><strong id="drawer-title">Details</strong><button id="close" className="ghost" aria-label="Close">Close</button></div>
  <div id="drawer-body"></div>
</aside>
<div id="scrim" className="scrim" hidden></div>

<dialog id="dlg" aria-labelledby="dlg-text">
  <form method="dialog">
    <p id="dlg-text"></p>
    <input id="dlg-input" hidden aria-label="Value" />
    <p id="dlg-err" className="err" hidden></p>
    <div className="row"><button value="cancel" className="ghost">Cancel</button><button value="ok" id="dlg-ok" className="ink">OK</button></div>
  </form>
</dialog>
    </>
  );
}
