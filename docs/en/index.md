# Install and set up OK-SP

OK-SP is a community-maintained Windows assistant for Silver Palace. It reads the game window locally. In v0.2.28 you can use the assistant in English or Simplified Chinese. **Use Simplified Chinese in the game for daily tasks, training and minigames.** With the game in English, recognition is limited to some story controls and intro quest prompts. On the global client, sign in, complete verification and select a server yourself.

> **Account risk** · Silver Palace prohibits third-party automation and simulated input. Using these features can lead to restrictions or a ban. Follow the game rules and avoid automated play.

## Choose a package

Choose one file from the [latest stable release](https://github.com/Els00Qan/ok-sp/releases/latest). Each package includes Python and runs on Windows x64.

| File | When to choose it |
| --- | --- |
| `*-setup-VERSION.exe` | Recommended for the native PyAppify launcher. Updates via Git and pip. |
| `*-http-update.exe` | Native PyAppify launcher with updates from GitHub and MirrorChyan. |
| `*-full-vVERSION.zip` | Portable edition. Extract the archive into a writable folder, open `ok-sp/ok-sp.exe` and click “启动应用” in PyAppify. |

The stable HTTP installer is also available as `ok-sp-vVERSION.exe` on [Baidu](https://pan.baidu.com/s/1bZzuUSgGQz5lQwk7iECnAQ?pwd=xy6b) (code `xy6b`) and [Quark](https://pan.quark.cn/s/0c71b7b00bda). [MirrorChyan](https://mirrorchyan.com/zh/projects?rid=ok-sp) requires a CD key.

Exit OK-SP before installing or extracting a new copy. All three packages include the standalone PyAppify launcher. Open `ok-sp.exe`, check its location before granting Windows permissions, then click **启动应用** (Launch App). Set the official game launcher separately under **Settings → Game Launcher**.

## Check the window preview

1. Choose **English** or **简体中文** under **Settings → Software → Language**. For the global client, open **Settings → Game Launcher → Server Settings** and select the appropriate client. You still need to select your server in the game.
2. Use the default key bindings and a 16∶9 game window of at least 1280 × 720. Go to **Capture → Recognize Once** and check the controls at both edges of the preview. Keep the game window out of its minimized state.
3. Click a task name to review its settings. With the assistant or game in the foreground, **F8** starts enabled trigger tasks. Start manual tasks on their own pages. Press **F8** during a task to stop it. **Esc** stays assigned to the game.

## Daily tasks and spending limits

**Spend Energy by Budget** is off by default and remembers your last choice. When enabled, it uses whole runs up to the available balance and the 210 Energy limit. A normal Training reward costs 30 Energy. A weekly boss reward costs 60. OK-SP does not buy Energy.

**Manual daily tasks start with both activity options enabled.** To collect free daily rewards only, turn off **Spend Energy by Budget**, **Use Coffee Workshop for Activity** and **Use Green Item for Activity**. The two activity options can use up to 30 Leisure points and one green item independently of the Training budget.

![Daily task list, stamina budget and reward settings](../images/daily.png)

## Scheduled tasks and rewards

Open **Scheduled Tasks**, add tasks in the desired order and select **Save Plan**, then **Run Saved Queue**. To launch the game automatically, put **Daily Tasks** first and enable **Launch & Enter Game**. **Allow spending per task settings** is off by default.

- If the next task needs to take over, the queue normally pauses to preserve unclaimed coffee rewards or Crimson Vine defeat rewards. **Skip coffee rewards on handoff** and **Skip Crimson Vine defeat rewards** both default to off. Each only applies during a queue handoff. Crimson Vine also requires a confirmed loss from this attempt, no reward budget and no Leisure spent. A standalone task, an old result or the last task with no successor will not trigger it. Leaving the results screen this way forfeits the reward permanently.
- **Auto-Retry on Loss** and **Claim Rewards** in Crimson Vine work independently. To keep the reward after the first defeat, turn both off and leave the handoff option off. In-game shop purchases use separate clues, outside the reward budget.

## Hotel and combat

**Hilbert Hotel** defaults to **Full run**, which can resume an existing stay. **First room weekly run** and **Elite run** only work with a new stay started by the current task. Both skip Energy chests. Use **Full run** for an existing save.

Hotel auto combat always uses **Simple Mode**. Standalone combat and manually started Training also support **Auto Rotation (Beta)** and **Combo scripts (beta)**. Disable the game's simplified combat setting first. Combo scripts use the active local set of character scripts under **Combo scripts**. Community sharing is unavailable.

## Settings and updates

Select **About → Check Updates**. Startup checks look for stable releases only. **Include Pre-releases** applies to a single manual check. Use the native launcher to manage versions in the full installer. For HTTP and portable editions, go to **Settings → App Launcher → Version Management** to choose a source, enter a MirrorChyan CD key or configure a proxy for GitHub updates. This proxy leaves game and MirrorChyan traffic unchanged.

The [FAQ](faq.md) covers rollback, weekly hotel limits, child sessions, OK-Manager and interrupted tasks.

[User guide in Chinese](https://github.com/Els00Qan/ok-sp/blob/main/使用说明.md) · [Advanced guide in Chinese](https://github.com/Els00Qan/ok-sp/blob/main/进阶使用说明.md) · [Combo scripts in Chinese](https://github.com/Els00Qan/ok-sp/blob/main/自动合轴说明.md) · [Release history](https://github.com/Els00Qan/ok-sp/blob/main/CHANGELOG.md) · [QQ feedback group 837651926](https://qm.qq.com/q/58wjnODNQI) · [Report an issue](https://github.com/Els00Qan/ok-sp/issues/new)
