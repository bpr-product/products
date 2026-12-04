import { useState, useId, type ReactNode, type InputHTMLAttributes } from 'react';
import { request } from '../../api/client';

export type Options = { google: boolean; email: boolean; password_minimum: number };
export type Session = { email: string; name: string; user_id?: string };

export function Field({ label, ...props }: InputHTMLAttributes<HTMLInputElement> & { label: string }) {
  return <label className="account-field"><span>{label}</span><input {...props} /></label>;
}
export function PasswordField({ label = 'Password', value, onChange, fresh = false, autoFocus = false, minimum = 1 }: {label?:string; value:string; onChange:(v:string)=>void; fresh?:boolean; autoFocus?:boolean; minimum?:number}) {
  const [visible,setVisible]=useState(false);const id=useId();
  return <div className="account-field"><label htmlFor={id}>{label}</label><div className="password-control"><input id={id} name={fresh?"new-password":"password"} type={visible?'text':'password'} value={value} onChange={e=>onChange(e.target.value)} autoComplete={fresh?'new-password':'current-password'} aria-describedby={fresh&&minimum>1?id+"-hint":undefined} required minLength={fresh?minimum:1} maxLength={128} autoFocus={autoFocus}/><button type="button" className="ghost" aria-label={visible?'Hide password':'Show password'} aria-pressed={visible} onClick={()=>setVisible(!visible)}>{visible?'Hide':'Show'}</button></div>{fresh&&minimum>1&&<span id={id+"-hint"} className="muted account-hint">At least {minimum} characters. A memorable passphrase is fine.</span>}</div>;
}
export function Notice({ children, error = false }: {children:ReactNode; error?:boolean}) { return <div className={'account-notice '+(error?'account-error':'')} role={error?'alert':'status'}>{children}</div>; }
export function Submit({ busy, children, danger=false, disabled=false }: {busy:boolean;children:ReactNode;danger?:boolean;disabled?:boolean}) { return <button className={danger?'danger account-submit':'ink account-submit'} disabled={busy||disabled} type="submit">{busy?<><span className="account-spinner" aria-hidden="true"/>Working…</>:children}</button>; }
export async function startGoogle(purpose: 'login'|'link'|'reauth') {
  const result = await request<{authorization_url:string}>('POST','/p/account/google/start',{purpose});
  const url=new URL(result.authorization_url);
  if(url.origin!=='https://accounts.google.com'||url.pathname!=='/o/oauth2/v2/auth') throw new Error('Invalid sign-in destination.');
  location.assign(url.href);
}
export function GoogleButton({disabled, onClick, children='Continue with Google'}:{disabled:boolean;onClick:()=>void;children?:ReactNode}) {
  return <button className="account-provider" type="button" disabled={disabled} onClick={onClick}><svg viewBox="0 0 48 48" width="19" height="19" aria-hidden="true"><path fill="#4285F4" d="M43.6 24.5c0-1.4-.1-2.7-.4-4H24v7.6h11c-.5 2.5-1.9 4.6-4.1 6.1v5h6.7c3.9-3.6 6-8.8 6-14.7z"/><path fill="#34A853" d="M24 44c5.5 0 10.1-1.8 13.5-4.8l-6.6-5c-1.8 1.2-4.1 1.9-6.9 1.9-5.3 0-9.8-3.6-11.4-8.5H5.7v5.2C9.1 39.5 16 44 24 44z"/><path fill="#FBBC05" d="M12.6 27.6a12 12 0 0 1 0-7.2v-5.2H5.7a20 20 0 0 0 0 17.6z"/><path fill="#EA4335" d="M24 11.9c3 0 5.7 1 7.8 3.1l5.9-5.9C34 5.9 29.5 4 24 4 16 4 9.1 8.5 5.7 15.2l6.9 5.2c1.6-4.9 6.1-8.5 11.4-8.5z"/></svg>{children}</button>;
}
export function signalSession() {
  try { localStorage.setItem('account-session-event',crypto.randomUUID()); } catch { /* browser storage disabled */ }
}
