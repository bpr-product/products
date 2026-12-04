import { createRoot, type Root } from 'react-dom/client';
import { AuthView } from './AuthView';
import { AccountView } from './AccountView';
import type { Session } from './components';
let authRoot:Root|null=null, settingsRoot:Root|null=null;
const hash=new URLSearchParams(location.hash.slice(1));
const flow=hash.get('auth');
const token=hash.get('token')||'';
if(flow)history.replaceState(null,'',location.pathname+location.search);
const result=new URLSearchParams(location.search).get('auth_result');
const notice=result==='conflict'?'Sign in with your existing account first, then link Google in Security. If Google uses a non-Gmail address, verify that address with email registration first.':result==='failed'?'Google sign-in could not be completed. If confirming your identity, use your password or email instead.':result==='success'?'Google sign-in completed.':'';
export const accountLink=flow==='email-change'||flow==='reauth';
export const publicLink=flow==='verify'||flow==='reset';
export function mountAuth(onLogin:(account:Session)=>void,unavailable=false,expired=false){const target=document.getElementById('page-login')!;target.hidden=false;authRoot??=createRoot(target);authRoot.render(<AuthView initial={flow==='verify'?'verify':flow==='reset'?'reset':'login'} token={token} notice={accountLink?'Sign in to confirm your account request.':expired?'Your session has ended. Sign in again.':notice} onLogin={onLogin} unavailable={unavailable}/>);}
export function hideAuth(){authRoot?.unmount();authRoot=null;document.getElementById('page-login')!.hidden=true;}
export function mountSettings(){settingsRoot??=createRoot(document.getElementById('account-settings')!);settingsRoot.render(<AccountView token={accountLink?token:''} notice={notice} flow={flow||''}/>);}
export function unmountSettings(){settingsRoot?.unmount();settingsRoot=null;}
