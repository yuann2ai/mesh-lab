#import <Cocoa/Cocoa.h>
#import <ServiceManagement/ServiceManagement.h>

static NSString *label(NSDictionary *v) {
    if ([v[@"state"] isEqual:@"ready"])
        return [NSString stringWithFormat:@"동기화 %ld/%@대   송신 %@  수신 %@",
                [v[@"online"] integerValue]+1,v[@"seats"],v[@"outbound"],v[@"inbound"]];
    return (@{@"new":@"가입 대기",@"paused":@"일시 중지",@"network":@"Tailscale 대기",
             @"orca":@"Orca 대기",@"blocked":@"동기화 차단됨",@"identity":@"기기 신원 확인 필요",
             @"storage":@"설정 저장 실패",@"listen":@"수신 포트 확인 필요"})[v[@"state"]?:@""]?:@"시작 중";
}
static NSString *hint(NSDictionary *v) {
    return (@{@"contact":@"상대 PC 응답 대기 중",@"review":@"두 PC의 코드를 대조하세요.",
             @"waiting":@"상대 PC 승인 대기 중",@"declined":@"가입 취소됨",@"joined":@"가입 기록 저장됨",
             @"invalid":@"주소와 기기 정보를 확인하세요.",@"unreachable":@"상대 PC의 Orca Mesh와 Tailscale을 확인하세요.",
             @"expired":@"가입 요청이 만료됐습니다.",@"revoked":@"기존 원격 접근은 각 PC의 Orca에서 해제하세요."})[v[@"notice"]?:@""]?:@"";
}
static NSAlert *dialog(NSString *title, NSString *detail) {
    NSAlert *a=[NSAlert new];a.messageText=title;a.informativeText=detail;
    [NSApp activateIgnoringOtherApps:YES];
    return a;
}
static NSString *ask(NSString *msg,NSString *initial){
    NSAlert *a=dialog(@"Orca Mesh 2",msg);
    NSTextField *field=[[NSTextField alloc]initWithFrame:NSMakeRect(0,0,310,26)];
    field.stringValue=initial;a.accessoryView=field;
    [a addButtonWithTitle:@"확인"];[a addButtonWithTitle:@"취소"];
    [a.window setInitialFirstResponder:field];
    return [a runModal]==NSAlertFirstButtonReturn?[field.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet]:@"";
}

@interface Companion : NSObject<NSApplicationDelegate>
@property(nonatomic,copy) NSString *folder;
@property(nonatomic,strong) NSStatusItem *item;
@property(nonatomic,strong) NSMenuItem *status,*review,*join,*login,*pause,*block;
@property(nonatomic,strong) NSTask *task;
@property(nonatomic,strong) NSPipe *input;
@property(nonatomic,strong) NSDictionary *view;
@property(nonatomic,strong) NSDate *attempt;
@property(nonatomic) BOOL quitting, paused;
@property(nonatomic) NSInteger lastLogin;
@end

@implementation Companion
- (NSTask *)core:(NSArray *)args{
    NSTask *t=[NSTask new];
    t.executableURL=[NSBundle.mainBundle URLForAuxiliaryExecutable:@"MeshCore"];
    t.currentDirectoryURL=[NSURL fileURLWithPath:self.folder isDirectory:YES];
    t.arguments=args;t.standardOutput=[NSPipe pipe];t.standardInput=[NSPipe pipe];
    return t;
}
- (BOOL)prepare{
    NSFileManager *fm=NSFileManager.defaultManager;
    if ([fm fileExistsAtPath:[self.folder stringByAppendingPathComponent:@"client.conf"]])return YES;
    NSString *name=ask(@"이 PC의 고유한 별명을 정하세요. 영문 소문자와 숫자로 시작하고 밑줄, 하이픈을 쓸 수 있습니다.",@"");
    if (!name.length)return NO;
    if (![[NSPredicate predicateWithFormat:@"SELF MATCHES %@",@"[a-z0-9][a-z0-9_-]{0,47}"] evaluateWithObject:name]||
        [name isEqual:@"local"]||[name isEqual:@"root"]){ [dialog(@"별명을 확인하세요.",@"Orca Mesh를 다시 시작하세요.") runModal];return NO; }
    if (![fm createDirectoryAtPath:self.folder withIntermediateDirectories:YES attributes:@{NSFilePosixPermissions:@0700} error:NULL])return NO;
    NSTask *t=[self core:@[@"init",name]];
    if (![t launchAndReturnError:NULL])return NO;
    [t waitUntilExit];
    if (t.terminationStatus!=0){[dialog(@"초기화 확인 필요",@"Orca와 Tailscale을 실행하고 다시 시작하세요.") runModal];return NO;}
    return YES;
}
- (void)send:(NSDictionary *)command{
    if (!self.task.running)return;
    NSMutableData *data=[[NSJSONSerialization dataWithJSONObject:command options:0 error:NULL] mutableCopy];
    [data appendBytes:"\n" length:1];
    [self.input.fileHandleForWriting writeData:data error:NULL];
}
- (void)loginState{
    NSInteger state=SMAppService.mainAppService.status;
    BOOL enabled=state==SMAppServiceStatusEnabled;
    self.login.state=enabled?NSControlStateValueOn:NSControlStateValueOff;
    if(self.lastLogin==state)return;
    self.lastLogin=state;
    NSDictionary *d=@{@"startup":@(enabled),@"loginState":@(state),@"version":@2};
    [[NSJSONSerialization dataWithJSONObject:d options:0 error:NULL]
     writeToFile:[self.folder stringByAppendingPathComponent:@"status.json"] atomically:YES];
}
- (void)show:(NSDictionary *)v{
    if(![v[@"version"] isEqual:@2])return;
    self.view=v;
    self.status.title=label(v);
    self.item.button.toolTip=[@"Orca Mesh\n" stringByAppendingString:label(v)];
    self.item.button.title=[v[@"pending"] boolValue]&&![v[@"approved"] boolValue]?@"Mesh ●":@"Mesh";
    self.paused=[v[@"state"] isEqual:@"paused"];
    BOOL ok=[v[@"state"] isEqual:@"new"]||[v[@"state"] isEqual:@"ready"];
    self.pause.title=self.paused?@"다시 시작":@"일시 중지";
    self.join.title=[v[@"registrar"] boolValue]?@"새 PC 초대…":@"기존 PC에 가입 요청…";
    self.join.enabled=ok&&![v[@"pending"] boolValue]&&([v[@"registrar"] boolValue]||![v[@"joined"] boolValue]);
    self.review.enabled=ok&&[v[@"pending"] boolValue]&&![v[@"issued"] boolValue];
    self.review.title=self.review.enabled?@"가입 요청 검토…":@"가입 요청 없음";
    self.block.hidden=[v[@"guests"] count]==0;
    NSMenu *menu=[NSMenu new];menu.autoenablesItems=NO;
    for(NSDictionary *g in v[@"guests"]){
        NSMenuItem *i=[menu addItemWithTitle:g[@"name"] action:@selector(blockGuest:) keyEquivalent:@""];
        i.representedObject=g;i.target=self;i.enabled=ok;
    }
    self.block.submenu=menu;
    [self loginState];
}
- (void)start:(id)sender{
    if(self.quitting||self.task.running||(self.attempt&&[self.attempt timeIntervalSinceNow]>-30))return;
    self.attempt=NSDate.date;
    NSTask *t=[self core:@[@"run"]];
    self.task=t;self.input=t.standardInput;
    if(![t launchAndReturnError:NULL]){self.status.title=@"MeshCore 실행 실패";return;}
    if(self.paused)[self send:@{@"action":@"pause"}];
    NSFileHandle *h=[t.standardOutput fileHandleForReading];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0),^{
        NSMutableData *buffer=[NSMutableData data];
        for(;;){
            @autoreleasepool{
                NSData *chunk=[h availableData];
                if(!chunk.length)break;
                [buffer appendData:chunk];
                NSRange match;
                while((match=[buffer rangeOfData:[NSData dataWithBytes:"\n" length:1] options:0 range:NSMakeRange(0,buffer.length)]).location!=NSNotFound){
                    NSData *line=[buffer subdataWithRange:NSMakeRange(0,match.location)];
                    [buffer replaceBytesInRange:NSMakeRange(0,NSMaxRange(match)) withBytes:NULL length:0];
                    NSDictionary *v=[NSJSONSerialization JSONObjectWithData:line options:0 error:NULL];
                    if(v)dispatch_async(dispatch_get_main_queue(),^{if(self.task==t&&!self.quitting)[self show:v];});
                }
            }
        }
        dispatch_async(dispatch_get_main_queue(),^{if(self.task==t&&!self.quitting)self.status.title=@"구성 확인 필요";});
    });
}
- (void)details:(id)sender{
    NSDictionary *v=self.view;if(!v)return;
    NSString *body=[NSString stringWithFormat:@"%@  %@\n%@\n명단 %@대 · 최근 송신 확인 %@대 · 확인 필요 %@대\n%@",
                    v[@"name"],v[@"address"],label(v),v[@"members"],v[@"verified"],v[@"issues"],hint(v)];
    [dialog(@"Orca Mesh 2",body) runModal];
}
- (void)invite:(id)sender{
    NSArray *c=self.view[@"candidates"];
    NSString *ip=ask(@"상대 PC의 Tailscale IPv4 주소를 입력하세요. 두 PC 모두 Orca Mesh 2가 실행 중이어야 합니다.",c.count==1?c[0]:@"");
    if(ip.length)[self send:@{@"action":@"join",@"ip":ip}];
}
- (void)confirm:(id)sender{
    NSDictionary *v=self.view;if(!v[@"request"])return;
    NSString *idValue=v[@"request"];
    if(!v[@"code"]){
        NSAlert *a=dialog(v[@"peer"],hint(v));
        [a addButtonWithTitle:@"기다리기"];[a addButtonWithTitle:@"요청 취소"];
        if([a runModal]==NSAlertSecondButtonReturn)[self send:@{@"action":@"decline",@"request":idValue}];
        return;
    }
    NSString *msg=[NSString stringWithFormat:@"%@\n확인 코드    %@",v[@"peer"],v[@"code"]];
    if([v[@"approved"] boolValue]){[dialog(msg,hint(v)) runModal];return;}
    NSAlert *a=dialog(msg,@"양쪽에서 기기와 코드가 일치하는지 확인하세요. 가입하면 메쉬의 모든 PC와 서로 원격 터미널 작업을 할 수 있습니다.");
    [a addButtonWithTitle:@"나중에"];[a addButtonWithTitle:@"거절"];[a addButtonWithTitle:@"승인"];
    NSInteger answer=[a runModal];
    if(answer==NSAlertSecondButtonReturn)[self send:@{@"action":@"decline",@"request":idValue}];
    if(answer==NSAlertThirdButtonReturn)[self send:@{@"action":@"approve",@"request":idValue,@"code":v[@"code"]}];
}
- (void)blockGuest:(NSMenuItem *)item{
    NSDictionary *g=item.representedObject;
    NSAlert *a=dialog([g[@"name"] stringByAppendingString:@" 동기화를 차단할까요?"],@"기존 원격 접근은 각 PC의 Orca에서 별도로 해제해야 합니다.");
    [a addButtonWithTitle:@"취소"];[a addButtonWithTitle:@"차단"];
    if([a runModal]==NSAlertSecondButtonReturn)[self send:@{@"action":@"block",@"key":g[@"key"]}];
}
- (void)loginClick:(id)sender{
    SMAppService *svc=SMAppService.mainAppService;
    NSError *e=nil;
    if(svc.status==SMAppServiceStatusEnabled)[svc unregisterAndReturnError:&e];else [svc registerAndReturnError:&e];
    [self loginState];
    if(e&&sender)[dialog(@"로그인 항목 확인 필요",@"시스템 설정에서 Orca Mesh 상태를 확인하세요.") runModal];
}
- (void)toggle:(id)sender{[self send:@{@"action":self.paused?@"resume":@"pause"}];}
- (void)refresh:(id)sender{[self send:@{@"action":@"refresh"}];}
- (void)applicationDidFinishLaunching:(NSNotification *)note{
    if(![self prepare]){[NSApp terminate:nil];return;}
    self.item=[NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
    self.item.button.title=@"Mesh";self.lastLogin=-1;
    NSMenu *m=[NSMenu new];m.autoenablesItems=NO;
    self.status=[m addItemWithTitle:@"시작 중" action:nil keyEquivalent:@""];self.status.enabled=NO;
    [m addItemWithTitle:@"상태 보기" action:@selector(details:) keyEquivalent:@""].target=self;
    [m addItem:NSMenuItem.separatorItem];
    self.review=[m addItemWithTitle:@"가입 요청 검토…" action:@selector(confirm:) keyEquivalent:@""];
    self.join=[m addItemWithTitle:@"가입 요청…" action:@selector(invite:) keyEquivalent:@""];
    self.block=[m addItemWithTitle:@"가입 기기 동기화 차단" action:nil keyEquivalent:@""];
    self.block.hidden=YES;self.review.enabled=NO;self.join.enabled=NO;self.review.target=self;self.join.target=self;
    [m addItemWithTitle:@"지금 동기화" action:@selector(refresh:) keyEquivalent:@""].target=self;
    self.pause=[m addItemWithTitle:@"일시 중지" action:@selector(toggle:) keyEquivalent:@""];
    self.login=[m addItemWithTitle:@"로그인 시 시작" action:@selector(loginClick:) keyEquivalent:@""];
    self.pause.target=self;self.login.target=self;
    [m addItem:NSMenuItem.separatorItem];
    [m addItemWithTitle:@"Orca Mesh 종료" action:@selector(terminate:) keyEquivalent:@"q"].target=NSApp;
    self.item.menu=m;
    if([NSProcessInfo.processInfo.arguments containsObject:@"--first-launch"]&&
       (SMAppService.mainAppService.status==SMAppServiceStatusNotRegistered||SMAppService.mainAppService.status==SMAppServiceStatusNotFound))
        [self loginClick:nil];
    [self loginState];
    [NSTimer scheduledTimerWithTimeInterval:5 target:self selector:@selector(start:) userInfo:nil repeats:YES];
    [self start:nil];
}
- (void)applicationWillTerminate:(NSNotification *)note{
    self.quitting=YES;[self send:@{@"action":@"quit"}];
    [self.input.fileHandleForWriting closeFile];
}
@end

int main(int argc,const char **argv){
    @autoreleasepool{
        if(argc==2&&!strcmp(argv[1],"--check"))return [label(@{@"state":@"new"}) isEqual:@"가입 대기"]?0:1;
        Companion *app=[Companion new];
        app.folder=[NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/OrcaMesh"];
        NSApplication *application=NSApplication.sharedApplication;
        [application setActivationPolicy:NSApplicationActivationPolicyAccessory];
        application.delegate=app;
        [application run];
        return 0;
    }
}
