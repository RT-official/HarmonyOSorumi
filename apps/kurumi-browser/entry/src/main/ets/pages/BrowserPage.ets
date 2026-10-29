import { common } from '@kit.AbilityKit';
import { preferences } from '@kit.ArkData';
import { request } from '@kit.BasicServicesKit';
import { fileIo } from '@kit.CoreFileKit';
import { webview } from '@kit.ArkWeb';
import { DUCK_AI_COMPATIBILITY_SCRIPT } from '../compat/DuckAi';

const HOME_URL: string = 'https://github.com/keowu/HarmonyOS';
const SEARCH_URL: string = 'https://duckduckgo.com/?q=';
const DUCK_AI_URL: string = 'https://duck.ai/chat?duckai=5';
const PREFERENCES_NAME: string = 'kurumi-browser';
const MAX_HISTORY_ITEMS: number = 250;
const MAX_TABS: number = 12;

class BrowserTab {
  id: number;
  controller: webview.WebviewController;
  url: string;
  title: string;
  progress: number = 0;
  loading: boolean = true;
  ready: boolean = false;
  canGoBack: boolean = false;
  canGoForward: boolean = false;
  incognito: boolean;
  error: string = '';
  duckAiStoragePrepared: boolean = false;

  constructor(id: number, url: string, incognito: boolean) {
    this.id = id;
    this.url = url;
    this.title = incognito ? 'Private tab' : 'New tab';
    this.incognito = incognito;
    this.controller = new webview.WebviewController();
  }
}

class PageRecord {
  title: string;
  url: string;
  visitedAt: number;

  constructor(title: string, url: string, visitedAt: number = Date.now()) {
    this.title = title;
    this.url = url;
    this.visitedAt = visitedAt;
  }
}

class DownloadRecord {
  id: string;
  name: string;
  url: string;
  path: string;
  received: number = 0;
  total: number = 0;
  status: string = 'Starting';

  constructor(id: string, name: string, url: string, path: string) {
    this.id = id;
    this.name = name;
    this.url = url;
    this.path = path;
  }
}

@Entry
@Component
struct BrowserPage {
  @State private tabs: BrowserTab[] = [new BrowserTab(1, HOME_URL, false)];
  @State private activeTabId: number = 1;
  @State private activeProgress: number = 0;
  @State private address: string = HOME_URL;
  @State private activePanel: string = '';
  @State private history: PageRecord[] = [];
  @State private favorites: PageRecord[] = [];
  @State private downloads: DownloadRecord[] = [];
  @State private notice: string = '';
  @State private homeUrl: string = HOME_URL;
  @State private javaScriptEnabled: boolean = true;
  @State private imagesEnabled: boolean = true;
  @State private debuggingEnabled: boolean = false;
  @State private duckAiTermsAccepted: boolean = false;

  private nextTabId: number = 2;
  private storage?: preferences.Preferences;
  private libraryLoaded: boolean = false;
  private downloadTasks: Map<string, request.agent.Task> = new Map<string, request.agent.Task>();

  aboutToAppear(): void {
    webview.WebviewController.setWebDebuggingAccess(false);
    this.loadLibrary();
  }

  aboutToDisappear(): void {
    if (this.tabs.some((tab: BrowserTab) => tab.incognito)) {
      webview.WebCookieManager.clearAllCookiesSync(true);
      webview.WebStorage.deleteAllData(true);
    }
  }

  private async loadLibrary(): Promise<void> {
    try {
      this.storage = await preferences.getPreferences(
        getContext(this) as common.UIAbilityContext,
        { name: PREFERENCES_NAME }
      );
      const historyValue = await this.storage.get('history', '[]');
      const favoritesValue = await this.storage.get('favorites', '[]');
      const downloadsValue = await this.storage.get('downloads', '[]');
      this.homeUrl = String(await this.storage.get('homeUrl', HOME_URL)) || HOME_URL;
      this.javaScriptEnabled = Boolean(await this.storage.get('javaScriptEnabled', true));
      this.imagesEnabled = Boolean(await this.storage.get('imagesEnabled', true));
      this.debuggingEnabled = Boolean(await this.storage.get('debuggingEnabled', false));
      this.duckAiTermsAccepted = Boolean(await this.storage.get('duckAiTermsAccepted', false));
      webview.WebviewController.setWebDebuggingAccess(this.debuggingEnabled);
      const savedHistory = JSON.parse(String(historyValue)) as PageRecord[];
      const savedFavorites = JSON.parse(String(favoritesValue)) as PageRecord[];
      const savedDownloads = JSON.parse(String(downloadsValue)) as DownloadRecord[];
      this.history = [...this.history, ...savedHistory].slice(0, MAX_HISTORY_ITEMS);
      this.favorites = [...this.favorites, ...savedFavorites].filter(
        (item: PageRecord, index: number, all: PageRecord[]) =>
          all.findIndex((candidate: PageRecord) => candidate.url === item.url) === index
      );
      this.downloads = [...this.downloads, ...savedDownloads.filter(
        (item: DownloadRecord) => !this.downloads.some((current: DownloadRecord) => current.id === item.id)
      )].map((item: DownloadRecord) => {
        if (!this.downloadTasks.has(item.id) && (item.status === 'Starting' || item.status === 'Downloading')) {
          item.status = 'Interrupted';
        }
        return item;
      });
      this.libraryLoaded = true;
      this.persistLibrary();
    } catch (error) {
      this.notice = `Unable to load browser data: ${String(error)}`;
    }
  }

  private persistLibrary(): void {
    if (this.storage === undefined || !this.libraryLoaded) {
      return;
    }

    try {
      this.storage.putSync('history', JSON.stringify(this.history));
      this.storage.putSync('favorites', JSON.stringify(this.favorites));
      this.storage.putSync('downloads', JSON.stringify(this.downloads.slice(0, 100)));
      this.storage.putSync('homeUrl', this.homeUrl);
      this.storage.putSync('javaScriptEnabled', this.javaScriptEnabled);
      this.storage.putSync('imagesEnabled', this.imagesEnabled);
      this.storage.putSync('debuggingEnabled', this.debuggingEnabled);
      this.storage.putSync('duckAiTermsAccepted', this.duckAiTermsAccepted);
      this.storage.flush().catch((error: Error) => {
        this.notice = `Unable to save browser data: ${String(error)}`;
      });
    } catch (error) {
      this.notice = `Unable to save browser data: ${String(error)}`;
    }
  }

  private activeTab(): BrowserTab {
    return this.tabs.find((tab: BrowserTab) => tab.id === this.activeTabId) ?? this.tabs[0];
  }

  private refreshTabs(): void {
    this.tabs = this.tabs.slice();
  }

  private normalizedAddress(value: string): string {
    const address = value.trim();
    if (address.length === 0) {
      return this.homeUrl || HOME_URL;
    }
    if (address.startsWith('http://') || address.startsWith('https://')) {
      return address;
    }
    if (address.includes('.') && !address.includes(' ')) {
      return `https://${address}`;
    }
    return `${SEARCH_URL}${encodeURIComponent(address)}`;
  }

  private navigate(value: string = this.address): void {
    const tab = this.activeTab();
    const destination = this.normalizedAddress(value);
    if (!tab.ready) {
      tab.error = 'ArkWeb is still starting.';
      this.refreshTabs();
      return;
    }

    this.activePanel = '';
    this.notice = '';
    tab.error = '';
    tab.url = destination;
    this.address = destination;
    tab.controller.loadUrl(destination);
    this.refreshTabs();
  }

  private selectTab(tab: BrowserTab): void {
    this.activeTabId = tab.id;
    this.activeProgress = tab.progress;
    this.address = tab.url;
    this.activePanel = '';
  }

  private showWebAlert(event: OnAlertEvent): boolean {
    AlertDialog.show({
      title: 'Message from this page',
      message: event.message,
      autoCancel: false,
      confirm: {
        value: 'OK',
        fontColor: '#650010',
        action: () => event.result.handleConfirm()
      }
    });
    return true;
  }

  private showWebConfirm(event: OnConfirmEvent | OnBeforeUnloadEvent): boolean {
    AlertDialog.show({
      title: 'Confirm action',
      message: event.message,
      autoCancel: false,
      primaryButton: {
        value: 'Cancel',
        action: () => event.result.handleCancel()
      },
      secondaryButton: {
        value: 'Continue',
        fontColor: '#650010',
        action: () => event.result.handleConfirm()
      }
    });
    return true;
  }

  private showWebPrompt(event: OnPromptEvent): boolean {
    AlertDialog.show({
      title: 'Input requested',
      message: event.message,
      autoCancel: false,
      primaryButton: {
        value: 'Cancel',
        action: () => event.result.handleCancel()
      },
      secondaryButton: {
        value: 'Continue',
        fontColor: '#650010',
        action: () => event.result.handlePromptConfirm(event.value)
      }
    });
    return true;
  }

  private createTab(incognito: boolean = false, url: string = ''): void {
    if (this.tabs.length >= MAX_TABS) {
      this.notice = `The browser supports up to ${MAX_TABS} open tabs.`;
      return;
    }

    const tab = new BrowserTab(this.nextTabId++, url || this.homeUrl, incognito);
    this.tabs.push(tab);
    this.tabs = this.tabs.slice();
    this.selectTab(tab);
  }

  private openDuckAi(): void {
    if (!this.javaScriptEnabled) {
      this.notice = 'Duck.ai requires JavaScript. Enable it in Settings.';
      this.activePanel = '';
      return;
    }

    if (!this.duckAiTermsAccepted) {
      AlertDialog.show({
        title: 'Use Duck.ai',
        message: 'DuckDuckGo anonymizes chats. By continuing, you accept the Duck.ai Privacy Policy and Terms of Service.',
        autoCancel: false,
        primaryButton: {
          value: 'Cancel',
          action: () => {}
        },
        secondaryButton: {
          value: 'Agree and continue',
          fontColor: '#650010',
          action: () => {
            this.duckAiTermsAccepted = true;
            this.persistLibrary();
            this.openDuckAiTab();
          }
        }
      });
      return;
    }

    this.openDuckAiTab();
  }

  private openDuckAiTab(): void {
    const privateSession = this.activeTab().incognito;
    const existing = this.tabs.find((tab: BrowserTab) =>
      tab.incognito === privateSession && tab.url.startsWith(DUCK_AI_URL)
    );
    if (existing !== undefined) {
      this.selectTab(existing);
      return;
    }
    this.createTab(privateSession, DUCK_AI_URL);
  }

  private prepareDuckAiStorage(tab: BrowserTab): boolean {
    if (!this.duckAiTermsAccepted || tab.duckAiStoragePrepared || !tab.url.startsWith('https://duck.ai/')) {
      return false;
    }

    tab.duckAiStoragePrepared = true;
    const script = "localStorage.setItem('duckaiHasAgreedToTerms', 'true');";
    tab.controller.runJavaScript(script)
      .then(() => tab.controller.refresh())
      .catch((error: Error) => {
        tab.duckAiStoragePrepared = false;
        tab.error = `Unable to prepare Duck.ai: ${String(error)}`;
        this.refreshTabs();
      });
    return true;
  }

  private installDuckAiCompatibility(tab: BrowserTab): void {
    if (!tab.url.startsWith('https://duck.ai/')) {
      return;
    }

    tab.controller.runJavaScript(DUCK_AI_COMPATIBILITY_SCRIPT).catch((error: Error) => {
      tab.error = `Unable to enable Duck.ai compatibility: ${String(error)}`;
      this.refreshTabs();
    });
  }

  private closeTab(tabId: number): void {
    const closing = this.tabs.find((tab: BrowserTab) => tab.id === tabId);
    this.tabs = this.tabs.filter((tab: BrowserTab) => tab.id !== tabId);

    if (closing?.incognito && !this.tabs.some((tab: BrowserTab) => tab.incognito)) {
      webview.WebCookieManager.clearAllCookiesSync(true);
      webview.WebStorage.deleteAllData(true);
    }

    if (this.tabs.length === 0) {
      this.tabs = [new BrowserTab(this.nextTabId++, this.homeUrl, false)];
    }
    if (!this.tabs.some((tab: BrowserTab) => tab.id === this.activeTabId)) {
      this.selectTab(this.tabs[this.tabs.length - 1]);
    }
    this.refreshTabs();
  }

  private updateHistoryState(tab: BrowserTab): void {
    if (!tab.ready) {
      return;
    }
    tab.canGoBack = tab.controller.accessBackward();
    tab.canGoForward = tab.controller.accessForward();
  }

  private recordVisit(tab: BrowserTab): void {
    if (tab.incognito || tab.url.length === 0) {
      return;
    }
    const latest = this.history[0];
    if (latest === undefined || latest.url !== tab.url) {
      this.history.unshift(new PageRecord(tab.title || tab.url, tab.url));
      this.history = this.history.slice(0, MAX_HISTORY_ITEMS);
      this.persistLibrary();
    }
  }

  private isFavorite(url: string): boolean {
    return this.favorites.some((item: PageRecord) => item.url === url);
  }

  private toggleFavorite(): void {
    const tab = this.activeTab();
    if (tab.incognito) {
      this.notice = 'Favorites are disabled in private tabs.';
      return;
    }
    if (this.isFavorite(tab.url)) {
      this.favorites = this.favorites.filter((item: PageRecord) => item.url !== tab.url);
    } else {
      this.favorites.unshift(new PageRecord(tab.title || tab.url, tab.url));
    }
    this.persistLibrary();
  }

  private clearHistory(): void {
    this.history = [];
    this.persistLibrary();
  }

  private openRecord(item: PageRecord): void {
    this.activePanel = '';
    this.address = item.url;
    this.navigate(item.url);
  }

  private safeFilename(url: string, disposition: string): string {
    const dispositionMatch = /filename\*?=(?:UTF-8''|["'])?([^"';]+)/i.exec(disposition);
    const candidate = dispositionMatch?.[1] ?? url.split('/').pop()?.split('?')[0] ?? '';
    let decoded = candidate;
    try {
      decoded = decodeURIComponent(candidate);
    } catch (_) {
      decoded = candidate;
    }
    decoded = decoded.replace(/[\\/:*?"<>|]/g, '_').replace(/^\.+/, '').trim();
    return decoded.length > 0 ? decoded : `download-${Date.now()}`;
  }

  private async startDownload(
    url: string,
    userAgent: string,
    contentDisposition: string,
    contentLength: number
  ): Promise<void> {
    const context = getContext(this) as common.UIAbilityContext;
    const name = this.safeFilename(url, contentDisposition);
    const directory = `${context.filesDir}/downloads`;
    const path = `${directory}/${name}`;

    try {
      if (!fileIo.accessSync(directory)) {
        fileIo.mkdirSync(directory, true);
      }
      const config: request.agent.Config = {
        action: request.agent.Action.DOWNLOAD,
        url: url,
        title: name,
        mode: request.agent.Mode.FOREGROUND,
        overwrite: true,
        saveas: path,
        headers: { 'User-Agent': userAgent },
        gauge: true,
        precise: true
      };
      const task = await request.agent.create(context, config);
      const item = new DownloadRecord(task.tid, name, url, path);
      item.total = contentLength > 0 ? contentLength : 0;
      this.downloads.unshift(item);
      this.downloads = this.downloads.slice();
      this.downloadTasks.set(task.tid, task);

      task.on('progress', (progress: request.agent.Progress) => {
        item.received = progress.processed;
        item.total = progress.sizes[0] > 0 ? progress.sizes[0] : item.total;
        item.status = 'Downloading';
        this.downloads = this.downloads.slice();
      });
      task.on('completed', (progress: request.agent.Progress) => {
        item.received = progress.processed;
        item.total = progress.sizes[0] > 0 ? progress.sizes[0] : item.total;
        item.status = 'Complete';
        this.downloads = this.downloads.slice();
        this.downloadTasks.delete(task.tid);
        this.persistLibrary();
      });
      task.on('failed', () => {
        item.status = 'Failed';
        this.downloads = this.downloads.slice();
        this.downloadTasks.delete(task.tid);
        this.persistLibrary();
      });
      await task.start();
      this.notice = `Downloading ${name}`;
      this.persistLibrary();
    } catch (error) {
      this.notice = `Download failed: ${String(error)}`;
    }
  }

  private formatSize(value: number): string {
    if (value < 1024) {
      return `${value} B`;
    }
    if (value < 1024 * 1024) {
      return `${(value / 1024).toFixed(1)} KB`;
    }
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  }

  private async cancelDownload(item: DownloadRecord): Promise<void> {
    const task = this.downloadTasks.get(item.id);
    if (task === undefined) {
      return;
    }
    try {
      await task.stop();
      item.status = 'Canceled';
      this.downloadTasks.delete(item.id);
      this.downloads = this.downloads.slice();
      this.persistLibrary();
    } catch (error) {
      this.notice = `Unable to cancel download: ${String(error)}`;
    }
  }

  @Builder
  private iconButton(label: string, enabled: boolean, action: () => void): void {
    Button(label)
      .width(34)
      .height(40)
      .fontSize(18)
      .fontColor(enabled ? '#202124' : '#A9ADB3')
      .backgroundColor(Color.Transparent)
      .padding(0)
      .enabled(enabled)
      .onClick(action)
  }

  @Builder
  private tabStrip(): void {
    Row({ space: 6 }) {
      Text('Kurumi')
        .fontSize(14)
        .fontWeight(FontWeight.Bold)
        .fontColor('#650010')
        .margin({ right: 4 })
      if (this.activeTab().incognito) {
        Text('◉').fontSize(13).fontColor('#650010')
      }
      Text(this.activeTab().title || 'New tab')
        .fontSize(13)
        .fontColor('#202124')
        .maxLines(1)
        .textOverflow({ overflow: TextOverflow.Ellipsis })
        .onClick(() => this.activePanel = 'tabs')
        .layoutWeight(1)

      Button(this.tabs.length.toString())
        .width(34)
        .height(30)
        .fontSize(13)
        .fontColor('#202124')
        .backgroundColor('#FFFFFF')
        .border({ width: 1, color: '#9AA0A6' })
        .borderRadius(5)
        .padding(0)
        .onClick(() => this.activePanel = 'tabs')

      Button('AI')
        .width(34)
        .height(30)
        .fontSize(12)
        .fontWeight(FontWeight.Bold)
        .fontColor('#650010')
        .backgroundColor('#F4EDEF')
        .borderRadius(5)
        .padding(0)
        .onClick(() => this.openDuckAi())

      Button('+')
        .width(34)
        .height(30)
        .fontSize(20)
        .fontColor('#202124')
        .backgroundColor(Color.Transparent)
        .padding(0)
        .onClick(() => this.createTab(false))
    }
    .width('100%')
    .height(40)
    .padding({ left: 12, right: 6, top: 5, bottom: 5 })
    .backgroundColor('#F1F3F6')
  }

  @Builder
  private toolbar(): void {
    Row({ space: 1 }) {
      this.iconButton('<', this.activeTab().canGoBack, () => {
        const tab = this.activeTab();
        if (tab.controller.accessBackward()) {
          tab.controller.backward();
        }
      })
      this.iconButton('>', this.activeTab().canGoForward, () => {
        const tab = this.activeTab();
        if (tab.controller.accessForward()) {
          tab.controller.forward();
        }
      })
      TextInput({ text: this.address, placeholder: 'Search or enter address' })
        .layoutWeight(1)
        .height(40)
        .fontSize(14)
        .backgroundColor(this.activeTab().incognito ? '#EEE9F2' : '#F1F3F4')
        .borderRadius(6)
        .padding({ left: 8, right: 8 })
        .enterKeyType(EnterKeyType.Go)
        .onChange((value: string) => this.address = value)
        .onSubmit(() => this.navigate())

      this.iconButton(this.activeTab().loading ? 'X' : 'R', this.activeTab().ready, () => {
        const tab = this.activeTab();
        if (tab.loading) {
          tab.controller.stop();
          tab.loading = false;
        } else if (tab.ready) {
          tab.controller.refresh();
        }
        this.refreshTabs();
      })
      this.iconButton('...', true, () => this.activePanel = this.activePanel === 'menu' ? '' : 'menu')
    }
    .width('100%')
    .height(54)
    .padding({ left: 2, right: 2 })
    .backgroundColor('#FFFFFF')
  }

  @Builder
  private menuPanel(): void {
    Column() {
      this.libraryHeader('Kurumi Browser')
      Text('BROWSING')
        .fontSize(11)
        .fontColor('#650010')
        .fontWeight(FontWeight.Bold)
        .width('100%')
        .padding({ left: 18, top: 16, bottom: 8 })
      this.menuItem('New tab', () => this.createTab(false))
      this.menuItem('New private tab', () => this.createTab(true))
      this.menuItem('Home', () => this.navigate(this.homeUrl))
      this.menuItem('Duck.ai', () => this.openDuckAi())
      this.menuItem(this.isFavorite(this.activeTab().url) ? 'Remove favorite' : 'Add favorite', () => {
        this.toggleFavorite();
        this.activePanel = '';
      })
      Text('LIBRARY')
        .fontSize(11)
        .fontColor('#650010')
        .fontWeight(FontWeight.Bold)
        .width('100%')
        .padding({ left: 18, top: 16, bottom: 8 })
      this.menuItem('Favorites', () => this.activePanel = 'favorites')
      this.menuItem('History', () => this.activePanel = 'history')
      this.menuItem(`Downloads (${this.downloads.length})`, () => this.activePanel = 'downloads')
      this.menuItem('Settings', () => this.activePanel = 'settings')
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#FFFFFF')
  }

  @Builder
  private menuItem(label: string, action: () => void): void {
    Row() {
      Text(label)
        .fontSize(15)
        .fontColor('#202124')
        .layoutWeight(1)
      Text('>')
        .fontSize(14)
        .fontColor('#89909B')
    }
      .width('100%')
      .height(48)
      .padding({ left: 18, right: 20 })
      .border({ width: { bottom: 1 }, color: '#EDF0F2' })
      .onClick(action)
  }

  @Builder
  private settingsPanel(): void {
    Column() {
      this.libraryHeader('Settings')
      Scroll() {
        Column({ space: 16 }) {
          Text('GENERAL').fontSize(12).fontColor('#650010').fontWeight(FontWeight.Bold)
          Text('Home page').fontSize(14)
          TextInput({ text: this.homeUrl, placeholder: 'Home page URL' })
            .width('100%')
            .height(42)
            .fontSize(14)
            .backgroundColor('#F1F3F4')
            .onChange((value: string) => this.homeUrl = value)
            .onSubmit(() => {
              this.homeUrl = this.normalizedAddress(this.homeUrl || HOME_URL);
              this.persistLibrary();
            })
          Button('Save home page')
            .width('100%')
            .height(40)
            .fontColor('#FFFFFF')
            .backgroundColor('#650010')
            .onClick(() => {
              this.homeUrl = this.normalizedAddress(this.homeUrl || HOME_URL);
              this.persistLibrary();
            })
          Text('Search engine: DuckDuckGo').fontSize(14).fontColor('#626872')
          Text('CONTENT').fontSize(12).fontColor('#650010').fontWeight(FontWeight.Bold)
          Row() {
            Text('JavaScript').fontSize(15).layoutWeight(1)
            Toggle({ type: ToggleType.Switch, isOn: this.javaScriptEnabled })
              .onChange((value: boolean) => {
                this.javaScriptEnabled = value;
                this.persistLibrary();
              })
          }
          Row() {
            Text('Load images').fontSize(15).layoutWeight(1)
            Toggle({ type: ToggleType.Switch, isOn: this.imagesEnabled })
              .onChange((value: boolean) => {
                this.imagesEnabled = value;
                this.persistLibrary();
              })
          }
          Text('PRIVACY & DEVELOPMENT').fontSize(12).fontColor('#650010').fontWeight(FontWeight.Bold)
          Row() {
            Text('Web debugging').fontSize(15).layoutWeight(1)
            Toggle({ type: ToggleType.Switch, isOn: this.debuggingEnabled })
              .onChange((value: boolean) => {
                this.debuggingEnabled = value;
                webview.WebviewController.setWebDebuggingAccess(value);
                this.persistLibrary();
              })
          }
          Button('Clear browsing history')
            .width('100%')
            .height(42)
            .fontColor('#650010')
            .backgroundColor('#F4EDEF')
            .onClick(() => this.clearHistory())
          Button('Clear cookies and site storage')
            .width('100%')
            .height(42)
            .fontColor('#650010')
            .backgroundColor('#F4EDEF')
            .onClick(() => {
              webview.WebCookieManager.clearAllCookiesSync(false);
              webview.WebStorage.deleteAllData(false);
              this.notice = 'Cookies and site storage cleared.';
            })
        }
        .width('100%')
        .alignItems(HorizontalAlign.Start)
        .padding({ left: 16, right: 16, top: 12, bottom: 24 })
      }
      .layoutWeight(1)
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#FFFFFF')
  }

  @Builder
  private tabsPanel(): void {
    Column() {
      this.libraryHeader('Open tabs')
      Row({ space: 8 }) {
        Button('New tab')
          .layoutWeight(1)
          .height(38)
          .fontSize(14)
          .fontColor('#FFFFFF')
          .backgroundColor('#650010')
          .borderRadius(5)
          .onClick(() => this.createTab(false))
        Button('Private tab')
          .layoutWeight(1)
          .height(38)
          .fontSize(14)
          .fontColor('#650010')
          .backgroundColor('#F4EDEF')
          .borderRadius(5)
          .onClick(() => this.createTab(true))
      }
      .width('100%')
      .padding({ left: 12, right: 12, top: 10, bottom: 10 })

      List({ space: 6 }) {
        ForEach(this.tabs, (tab: BrowserTab) => {
          ListItem() {
            Row({ space: 8 }) {
              if (tab.incognito) {
                Text('◉').fontSize(14).fontColor('#650010')
              }
              Column({ space: 3 }) {
                Text(tab.title || 'New tab')
                  .fontSize(14)
                  .fontColor('#202124')
                  .maxLines(1)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
                Text(tab.url)
                  .fontSize(11)
                  .fontColor('#626872')
                  .maxLines(1)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
              }
              .alignItems(HorizontalAlign.Start)
              .layoutWeight(1)
              .onClick(() => this.selectTab(tab))
              Button('×')
                .width(34)
                .height(34)
                .fontSize(18)
                .fontColor('#626872')
                .backgroundColor(Color.Transparent)
                .padding(0)
                .onClick(() => this.closeTab(tab.id))
            }
            .width('100%')
            .height(62)
            .padding({ left: 12, right: 5 })
            .backgroundColor(tab.id === this.activeTabId ? '#F4EDEF' : '#F7F8FA')
            .borderRadius(6)
          }
        }, (tab: BrowserTab) => tab.id.toString())
      }
      .layoutWeight(1)
      .width('100%')
      .padding({ left: 12, right: 12, bottom: 12 })
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#FFFFFF')
  }

  @Builder
  private libraryHeader(title: string, clearAction?: () => void): void {
    Row() {
      Button('‹')
        .width(40)
        .height(40)
        .fontSize(24)
        .fontColor('#202124')
        .backgroundColor(Color.Transparent)
        .onClick(() => this.activePanel = '')
      Text(title).fontSize(20).fontWeight(FontWeight.Bold).layoutWeight(1)
      if (clearAction !== undefined) {
        Button('Clear')
          .height(36)
          .fontSize(13)
          .fontColor('#650010')
          .backgroundColor(Color.Transparent)
          .onClick(clearAction)
      }
    }
    .width('100%')
    .height(52)
    .padding({ left: 4, right: 10 })
    .border({ width: { bottom: 1 }, color: '#E2E4E8' })
  }

  @Builder
  private recordsPanel(title: string, records: PageRecord[], clearAction?: () => void): void {
    Column() {
      this.libraryHeader(title, clearAction)
      if (records.length === 0) {
        Text(`No ${title.toLowerCase()} yet.`)
          .fontSize(14)
          .fontColor('#626872')
          .margin({ top: 48 })
      } else {
        List({ space: 1 }) {
          ForEach(records, (item: PageRecord) => {
            ListItem() {
              Column({ space: 4 }) {
                Text(item.title || item.url)
                  .fontSize(15)
                  .fontColor('#202124')
                  .maxLines(1)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
                Text(item.url)
                  .fontSize(12)
                  .fontColor('#626872')
                  .maxLines(1)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
              }
              .width('100%')
              .alignItems(HorizontalAlign.Start)
              .padding({ left: 14, right: 14, top: 11, bottom: 11 })
              .onClick(() => this.openRecord(item))
            }
          }, (item: PageRecord) => `${item.url}-${item.visitedAt}`)
        }
        .layoutWeight(1)
        .width('100%')
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#FFFFFF')
  }

  @Builder
  private downloadsPanel(): void {
    Column() {
      this.libraryHeader('Downloads', () => {
        this.downloads = this.downloads.filter((item: DownloadRecord) => this.downloadTasks.has(item.id));
        this.persistLibrary();
      })
      if (this.downloads.length === 0) {
        Text('Downloaded files will appear here.')
          .fontSize(14)
          .fontColor('#626872')
          .margin({ top: 48 })
      } else {
        List({ space: 1 }) {
          ForEach(this.downloads, (item: DownloadRecord) => {
            ListItem() {
              Column({ space: 5 }) {
                Row() {
                  Text(item.name)
                    .fontSize(15)
                    .fontColor('#202124')
                    .maxLines(1)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })
                    .layoutWeight(1)
                  Text(item.status).fontSize(12).fontColor(item.status === 'Failed' ? '#B3261E' : '#626872')
                  if (this.downloadTasks.has(item.id)) {
                    Button('X')
                      .width(30)
                      .height(30)
                      .padding(0)
                      .fontColor('#650010')
                      .backgroundColor(Color.Transparent)
                      .onClick(() => this.cancelDownload(item))
                  }
                }
                Progress({
                  value: item.received,
                  total: item.total > 0 ? item.total : Math.max(1, item.received),
                  type: ProgressType.Linear
                })
                  .width('100%')
                  .height(3)
                  .color('#650010')
                Text(`${this.formatSize(item.received)}${item.total > 0 ? ` / ${this.formatSize(item.total)}` : ''}`)
                  .fontSize(12)
                  .fontColor('#626872')
                Text(item.path)
                  .fontSize(11)
                  .fontColor('#626872')
                  .maxLines(2)
              }
              .width('100%')
              .alignItems(HorizontalAlign.Start)
              .padding({ left: 14, right: 14, top: 11, bottom: 11 })
            }
          }, (item: DownloadRecord) => item.id)
        }
        .layoutWeight(1)
        .width('100%')
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#FFFFFF')
  }

  @Builder
  private browserViews(): void {
    Stack() {
      ForEach(this.tabs.filter((tab: BrowserTab) => tab.id === this.activeTabId), (tab: BrowserTab) => {
        Web({ src: '', controller: tab.controller, incognitoMode: tab.incognito })
            .width('100%')
            .height('100%')
            .javaScriptAccess(this.javaScriptEnabled)
            .domStorageAccess(true)
            .onlineImageAccess(this.imagesEnabled)
            .onAlert((event: OnAlertEvent) => this.showWebAlert(event))
            .onConfirm((event: OnConfirmEvent) => this.showWebConfirm(event))
            .onPrompt((event: OnPromptEvent) => this.showWebPrompt(event))
            .onBeforeUnload((event: OnBeforeUnloadEvent) => this.showWebConfirm(event))
            .onControllerAttached(() => {
              if (!tab.ready) {
                tab.ready = true;
                tab.controller.loadUrl(tab.url);
              }
              if (tab.id === this.activeTabId) {
                this.refreshTabs();
              }
            })
            .onPageBegin((event: OnPageBeginEvent) => {
              tab.loading = true;
              tab.progress = 0;
              if (tab.id === this.activeTabId) {
                this.activeProgress = 0;
              }
              tab.error = '';
              if (event?.url) {
                tab.url = event.url;
                if (tab.id === this.activeTabId) {
                  this.address = event.url;
                }
              }
              this.refreshTabs();
            })
            .onProgressChange((event: OnProgressChangeEvent) => {
              const progress = event?.newProgress ?? 0;
              if (Math.abs(progress - tab.progress) < 5 && progress !== 100) {
                return;
              }
              tab.progress = progress;
              if (tab.id === this.activeTabId) {
                this.activeProgress = progress;
              }
            })
            .onTitleReceive((event: OnTitleReceiveEvent) => {
              if (event?.title && event.title !== tab.title) {
                tab.title = event.title;
                this.refreshTabs();
              }
            })
            .onPageEnd((event: OnPageEndEvent) => {
              tab.loading = false;
              tab.progress = 100;
              if (tab.id === this.activeTabId) {
                this.activeProgress = 100;
              }
              if (event?.url) {
                tab.url = event.url;
                if (tab.id === this.activeTabId) {
                  this.address = event.url;
                }
              }
              if (this.prepareDuckAiStorage(tab)) {
                return;
              }
              this.installDuckAiCompatibility(tab);
              this.updateHistoryState(tab);
              this.recordVisit(tab);
              this.refreshTabs();
            })
            .onErrorReceive((event: OnErrorReceiveEvent) => {
              if (!event.request.isMainFrame()) {
                return;
              }
              tab.loading = false;
              tab.error = event?.error?.getErrorInfo() ?? 'Unable to load this page.';
              this.updateHistoryState(tab);
              this.refreshTabs();
            })
            .onDownloadStart((event: OnDownloadStartEvent) => {
              this.startDownload(event.url, event.userAgent, event.contentDisposition, event.contentLength);
            })
      }, (tab: BrowserTab) => tab.id.toString())
    }
    .width('100%')
    .height('100%')
  }

  build() {
    Column() {
      this.tabStrip()
      this.toolbar()

      if (this.activeTab().loading && this.activePanel === '') {
        Progress({ value: this.activeProgress, total: 100, type: ProgressType.Linear })
          .width('100%')
          .height(2)
          .color('#650010')
          .backgroundColor('#E5E7EB')
      }

      if (this.notice.length > 0 || this.activeTab().error.length > 0) {
        Row() {
          Text(this.activeTab().error || this.notice)
            .layoutWeight(1)
            .fontSize(12)
            .fontColor(this.activeTab().error ? '#8A0015' : '#384152')
            .maxLines(2)
          Button('×')
            .width(30)
            .height(30)
            .fontColor('#626872')
            .backgroundColor(Color.Transparent)
            .onClick(() => {
              this.notice = '';
              this.activeTab().error = '';
              this.refreshTabs();
            })
        }
        .width('100%')
        .padding({ left: 12, right: 5, top: 5, bottom: 5 })
        .backgroundColor(this.activeTab().error ? '#FFF1F2' : '#F0F4FA')
      }

      Stack() {
        this.browserViews()
        if (this.activePanel === 'history') {
          this.recordsPanel('History', this.history, () => this.clearHistory())
        } else if (this.activePanel === 'favorites') {
          this.recordsPanel('Favorites', this.favorites)
        } else if (this.activePanel === 'downloads') {
          this.downloadsPanel()
        } else if (this.activePanel === 'tabs') {
          this.tabsPanel()
        } else if (this.activePanel === 'menu') {
          this.menuPanel()
        } else if (this.activePanel === 'settings') {
          this.settingsPanel()
        }
      }
      .layoutWeight(1)
      .width('100%')
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#FFFFFF')
  }
}
