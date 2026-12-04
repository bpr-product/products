import { useEffect, useState, type FormEvent } from 'react';
import { request } from '../../api/client';
import { Field, PasswordField, Notice, Submit, GoogleButton, startGoogle, signalSession, type Options, type Session } from './components';

type Screen = 'login'|'register'|'forgot'|'verify'|'reset'|'resend'|'pending'|'success';
type Props = { initial?: Screen; token?: string; notice?: string; onLogin:(account:Session)=>void; unavailable?:boolean };
const copy:Record<Screen,[string,string]> = {
  login:['Welcome back.','Pick up where you left off.'], register:['Make space for your work.','Create an account to keep your knowledge, decisions and projects together.'], forgot:['Let’s get you back in.','Enter your email and we’ll send password reset instructions.'], verify:['Confirm your email.','Enter the password you chose when registering to finish verification.'], reset:['Choose a new password.','You’ll be signed out of previous sessions.'], resend:['Verify your email.','Enter your email and password to request a new verification link.'], pending:['Check your inbox.','If the address is eligible, an email will arrive shortly. Check spam if you cannot find it.'], success:['You’re ready.','Sign in to continue to your workspace.']
};
export function AuthView({initial='login',token='',notice='',onLogin,unavailable=false}:Props) {
  const [screen,setScreen]=useState<Screen>(initial), [email,setEmail]=useState(''), [name,setName]=useState(''), [password,setPassword]=useState(''), [busy,setBusy]=useState(false), [error,setError]=useState(''), [info,setInfo]=useState(notice), [options,setOptions]=useState<Options|null>(null), [last,setLast]=useState<Screen>('register');
  useEffect(()=>{request<Options>('GET','/p/account/options').then(setOptions).catch(()=>setOptions(null));},[]);
  function go(next:Screen) { if(busy)return;setScreen(next);setPassword('');setError('');setInfo(''); }
  async function submit(e:FormEvent) {
    e.preventDefault();if(busy)return;setBusy(true);setError('');setInfo('');
    try {
      if(screen==='login') {
        const data=await request<Session & {verification_required?:boolean}>('POST','/p/account/login',{email,password});
        if(data.verification_required){setScreen('resend');setInfo('Verify your email before signing in.');return;}
        signalSession();onLogin(data);return;
      }
      if(screen==='register')await request('POST','/p/account/register',{name,email,password});
      if(screen==='forgot')await request('POST','/p/account/recovery',{email});
      if(screen==='resend')await request('POST','/p/account/verification/resend',{email,password});
      if(screen==='verify')await request('POST','/p/account/verify',{token,password});
      if(screen==='reset')await request('POST','/p/account/password/reset',{token,password});
      if(screen==='reset')signalSession();
      setLast(screen);setPassword('');setScreen(screen==='verify'||screen==='reset'?'success':'pending');
    } catch(e){setError((e as Error).message);} finally{setBusy(false);}
  }
  async function google(){setBusy(true);setError('');try{await startGoogle('login');}catch(e){setError((e as Error).message);setBusy(false);}}
  const emailField=['login','register','forgot','resend'].includes(screen);
  const passwordField=['login','register','resend','verify','reset'].includes(screen);
  const formVisible=!['pending','success'].includes(screen);
  const emailUnavailable=['register','forgot','resend'].includes(screen)&&options?.email===false;
  return <main className="auth-layout"><section className="auth-story" aria-hidden="true"><div className="auth-story-inner"><span className="mark">HUSH</span><div className="auth-orbit"><div/><div/><div/><span>h.</span></div><p className="auth-kicker">A workspace that remembers.</p><h2>Less searching.<br/>More clarity.</h2><p className="muted">Keep decisions, conversations and commitments close, even when work moves fast.</p></div><span className="auth-footnote">Your work. Your context.</span></section><section className="auth-side"><div className="auth-content" key={screen}><span className="mark auth-mobile-mark">HUSH</span><p className="auth-kicker">YOUR WORKSPACE</p><h1>{copy[screen][0]}</h1><p className="muted auth-description">{copy[screen][1]}</p>{unavailable&&<Notice error>HUSH is temporarily unavailable. <button className="text-button" onClick={()=>location.reload()}>Try again</button></Notice>}{info&&<Notice>{info}</Notice>}{error&&<Notice error>{error}</Notice>}
  {formVisible&&<form className="account-form" onSubmit={submit}>
    {screen==='register'&&<Field label="Full name" name="name" value={name} onChange={e=>setName(e.target.value)} autoComplete="name" maxLength={100} required autoFocus />}
    {emailField&&<Field label="Email address" name="email" type="email" value={email} onChange={e=>setEmail(e.target.value)} autoComplete="username" maxLength={254} required autoFocus={screen!=='register'}/>}
    {passwordField&&<PasswordField value={password} onChange={setPassword} fresh={screen==='register'||screen==='reset'} minimum={options?.password_minimum??1} autoFocus={!emailField}/>}
    {screen==='login'&&<button type="button" className="text-button auth-forgot" onClick={()=>go('forgot')}>Forgot password?</button>}
    {emailUnavailable&&<Notice error>Email verification and recovery are not configured. Ask your workspace administrator to enable email delivery.</Notice>}
    <Submit busy={busy} disabled={emailUnavailable}>{({login:'Sign in',register:'Create account',forgot:'Send reset link',verify:'Verify email',reset:'Reset password',resend:'Send verification link'} as Partial<Record<Screen,string>>)[screen]}</Submit>
  </form>}
  {['login','register'].includes(screen)&&options?.google&&<><div className="auth-divider"><span>or</span></div><GoogleButton disabled={busy} onClick={google}/></>}
  {screen==='login'?<p className="auth-switch">New to HUSH? <button className="text-button" onClick={()=>go('register')}>Create an account</button></p>:screen==='pending'?<div className="auth-links"><button className="ink" onClick={()=>go('login')}>Back to sign in</button><button className="text-button" onClick={()=>go(last)}>Request another email</button></div>:screen==='success'?<button className="ink account-submit" onClick={()=>go('login')}>Sign in</button>:<p className="auth-switch"><button className="text-button" onClick={()=>go('login')}>Back to sign in</button>{screen==='verify'&&<> · <button className="text-button" onClick={()=>go('register')}>Start registration again</button></>}</p>}
  </div></section></main>;
}
