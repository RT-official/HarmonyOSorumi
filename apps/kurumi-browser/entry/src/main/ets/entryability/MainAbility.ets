import { AbilityConstant, Configuration, UIAbility, Want } from '@kit.AbilityKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { window } from '@kit.ArkUI';

const DOMAIN = 0x0000;

export default class MainAbility extends UIAbility {
  onCreate(want: Want, launchParam: AbilityConstant.LaunchParam): void {
    hilog.info(DOMAIN, 'KurumiBrowser', 'MainAbility created');
  }

  onDestroy(): void {
    hilog.info(DOMAIN, 'KurumiBrowser', 'MainAbility destroyed');
  }

  onWindowStageCreate(windowStage: window.WindowStage): void {
    windowStage.loadContent('pages/BrowserPage', (error) => {
      if (error.code) {
        hilog.error(DOMAIN, 'KurumiBrowser', 'Unable to load BrowserPage: %{public}s', JSON.stringify(error));
      }
    });
  }

  onWindowStageDestroy(): void {
    hilog.info(DOMAIN, 'KurumiBrowser', 'Window stage destroyed');
  }

  onForeground(): void {
    hilog.info(DOMAIN, 'KurumiBrowser', 'Ability entered foreground');
  }

  onBackground(): void {
    hilog.info(DOMAIN, 'KurumiBrowser', 'Ability entered background');
  }

  onConfigurationUpdate(configuration: Configuration): void {
    hilog.info(DOMAIN, 'KurumiBrowser', 'Configuration updated');
  }
}
