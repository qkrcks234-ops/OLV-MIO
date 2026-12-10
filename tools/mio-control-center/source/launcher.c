/* Console-free x64 bootstrap for MIO Control Center. No CRT or network access. */
typedef unsigned short W;
typedef unsigned long D;
typedef long long I;
#define API __declspec(dllimport)
API D __stdcall GetModuleFileNameW(void*,W*,D);
API unsigned int __stdcall GetSystemDirectoryW(W*,unsigned int);
API I __stdcall ShellExecuteW(void*,const W*,const W*,const W*,const W*,int);
API int __stdcall MessageBoxW(void*,const W*,const W*,unsigned int);
API void __stdcall ExitProcess(unsigned int);
static W folder[32768], exe[32768], args[32768];
static unsigned int append(W *d,unsigned int n,const W *s) {while(*s && n<32767) d[n++]=*s++; d[n]=0; return n;}
static void fail(const W *m) {MessageBoxW(0,m,L"MIO Control Center",0x10); ExitProcess(1);}
void mainCRTStartup(void) {
 D n=GetModuleFileNameW(0,folder,32768); if(!n||n>=32768) fail(L"Could not locate launcher directory.");
 while(n && folder[n-1]!=L'\\') --n; if(!n) fail(L"Could not locate launcher directory.");
 folder[n-1]=0;
 unsigned int p=GetSystemDirectoryW(exe,32768); if(!p||p>32600) fail(L"Could not locate Windows PowerShell.");
 append(exe,p,L"\\WindowsPowerShell\\v1.0\\powershell.exe");
 if(n>32500) fail(L"Launcher path is too long.");
 p=append(args,0,L"-NoLogo -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File \"");
 p=append(args,p,folder); p=append(args,p,L"\\MIO-Control-Center.ps1\"");
 I result=ShellExecuteW(0,L"runas",exe,args,folder,0);
 if(result<=32) fail(L"Administrator launch was cancelled or failed. Check that Windows PowerShell is available.");
 ExitProcess(0);
}
