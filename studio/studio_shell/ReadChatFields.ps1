param([long]$HandleValue,[int]$OwnerProcess,[long]$Birth)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding=New-Object System.Text.UTF8Encoding($false)
$a=[System.Windows.Automation.AutomationElement]
$p=Get-Process -Id $OwnerProcess
if($p.Path -ine 'C:\Program Files\Tencent\Weixin\Weixin.exe' -or $p.StartTime.ToFileTimeUtc() -ne $Birth){exit 2}
$textView=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::ChatTextItemView')
$fileView=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::ChatFileItemView')
$where=New-Object System.Windows.Automation.OrCondition($textView,$fileView)
$inputView=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::ChatInputField')
$editView=New-Object System.Windows.Automation.PropertyCondition($a::ControlTypeProperty,[System.Windows.Automation.ControlType]::Edit)
$viewerInputs=New-Object System.Windows.Automation.OrCondition($inputView,$editView)
$imageView=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::ChatImageItemView')
$referView=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::ChatBubbleReferItemView')
$mediaView=New-Object System.Windows.Automation.OrCondition($imageView,$referView)
$echoView=New-Object System.Windows.Automation.OrCondition($where,$mediaView)
while($null -ne ($operation=[Console]::ReadLine())){
    try {
        $window=$a::FromHandle([IntPtr]$HandleValue)
        $c=$window.Current
        if($p.HasExited -or $c.ProcessId -ne $OwnerProcess -or $c.NativeWindowHandle -ne $HandleValue -or $c.ClassName -cne 'mmui::ChatSingleWindow'){exit 3}
        if($operation -match '^empty-main ([0-9]+)$'){
            $handle=[long]$Matches[1]
            $main=$a::FromHandle([IntPtr]$handle)
            $m=$main.Current
            if($m.ProcessId -ne $OwnerProcess -or $m.NativeWindowHandle -ne $handle -or $m.IsOffscreen){throw 'main'}
            if($m.ClassName -ceq 'mmui::MainWindow'){$inputs=$inputView}
            elseif($m.ClassName -ceq 'mmui::PreviewWindow'){$inputs=$viewerInputs}
            else{throw 'main'}
            $busy=$false
            foreach($item in $main.FindAll([System.Windows.Automation.TreeScope]::Descendants,$inputs)){
                if(!$item.Current.IsOffscreen){$busy=$true;break}
            }
            [Console]::WriteLine((ConvertTo-Json -InputObject @{empty=!$busy} -Compress))
            continue
        }
        if($operation -in @('photos','media','echo-rows')){
            $origin=$c.BoundingRectangle.Top
            $condition=if($operation -eq 'echo-rows'){$echoView}elseif($operation -eq 'media'){$mediaView}else{$imageView}
            $photos=foreach($item in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants,$condition)){
                $s=$item.Current
                if($s.ProcessId -eq $OwnerProcess -and !$s.IsOffscreen -and $s.IsEnabled){
                    $sticker=$s.ClassName -eq 'mmui::ChatBubbleReferItemView'
                    $video=$sticker -and $operation -eq 'media' -and $s.Name -cmatch '^(?:视频|視頻) [^\d\r\n]{0,2}\d{1,2}:\d{2}$'
                    if($sticker -and !$video -and $s.Name -cnotmatch '^(?:动画表情|動畫表情)(?: \[[^\]\r\n]+\])?$'){continue}
                    if($operation -eq 'echo-rows'){
                        [pscustomobject]@{y=[int]($s.BoundingRectangle.Top-$origin);h=[int]$s.BoundingRectangle.Height;id=($item.GetRuntimeId() -join '.');image=($s.ClassName -eq 'mmui::ChatImageItemView')}
                        continue
                    }
                    [pscustomobject]@{y=[int]($s.BoundingRectangle.Top-$origin);h=[int]$s.BoundingRectangle.Height;id=($item.GetRuntimeId() -join '.');sticker=($sticker -and !$video);video=$video}
                }
            }
            [Console]::WriteLine((ConvertTo-Json -InputObject @($photos) -Compress))
            continue
        }
        if($operation -match '^photo-viewer ([0-9]+) (inspect|download)$'){
            $handle=[long]$Matches[1]
            $download=$Matches[2] -eq 'download'
            $viewer=$a::FromHandle([IntPtr]$handle)
            $v=$viewer.Current
            if($v.ProcessId -ne $OwnerProcess -or $v.NativeWindowHandle -ne $handle -or $v.ClassName -cne 'mmui::PreviewWindow' -or $v.IsOffscreen){throw 'viewer'}
            $buttons=foreach($item in $viewer.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)){
                $s=$item.Current
                if($s.ProcessId -eq $OwnerProcess -and !$s.IsOffscreen -and $s.IsEnabled -and
                   $s.Name -match '^(查看原图|查看原圖|下载原图|下載原圖|View Original)(\s|\(|（|$)'){$item}
            }
            $buttons=@($buttons)
            if($buttons.Count -eq 1 -and $download){
                $buttons[0].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
            }
            [Console]::WriteLine((ConvertTo-Json -InputObject @{viewer=$true;original=$buttons.Count} -Compress))
            continue
        }
        if($operation -ne 'read'){
            $editors=$window.FindAll([System.Windows.Automation.TreeScope]::Descendants,$inputView)
            if($editors.Count -ne 1){throw 'editor'}
            $editor=$editors[0]
            $e=$editor.Current
            if($e.ProcessId -ne $OwnerProcess -or $e.IsOffscreen -or !$e.IsEnabled -or $e.ControlType -ne [System.Windows.Automation.ControlType]::Edit){throw 'binding'}
            $value=$editor.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
            $text=$editor.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern)
            $current=[string]$value.Current.Value
            if(![string]::Equals($current,$text.DocumentRange.GetText(-1),[StringComparison]::Ordinal)){throw 'disagree'}
            if($operation -eq 'occupied'){
                [Console]::WriteLine((ConvertTo-Json -InputObject @{occupied=($current.Length -gt 0)} -Compress))
            } elseif($operation -eq 'editor'){
                [Console]::WriteLine((ConvertTo-Json -InputObject @{text=$current;writable=!$value.Current.IsReadOnly} -Compress))
            } else {
                $change=ConvertFrom-Json -InputObject $operation
                if($change.op -cne 'replace' -or $value.Current.IsReadOnly -or $change.before -isnot [string] -or $change.after -isnot [string] -or
                   ![string]::Equals($current,$change.before,[StringComparison]::Ordinal) -or
                   ![string]::Equals($value.Current.Value,$change.before,[StringComparison]::Ordinal)){throw 'changed'}
                $value.SetValue($change.after)
                [Console]::WriteLine('{"changed":true}')
            }
            continue
        }
        $origin=$c.BoundingRectangle.Top
        $rows=foreach($item in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants,$where)){
            $s=$item.Current
            if($s.ProcessId -ne $OwnerProcess -or $s.IsOffscreen -or $s.ClassName -notin @('mmui::ChatTextItemView','mmui::ChatFileItemView')){continue}
            if($s.ClassName -eq 'mmui::ChatFileItemView'){
                $parts=foreach($child in $item.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)){
                    $v=$child.Current
                    if($v.ProcessId -eq $OwnerProcess -and !$v.IsOffscreen -and $v.Name -and $v.Name.Length -le 300){$v.Name}
                }
                [pscustomobject]@{y=[int]($s.BoundingRectangle.Top-$origin);h=[int]$s.BoundingRectangle.Height;text=$s.Name;parts=@($parts);file=$true}
            } elseif($s.Name){
                [pscustomobject]@{y=[int]($s.BoundingRectangle.Top-$origin);h=[int]$s.BoundingRectangle.Height;text=$s.Name;file=$false;id=($item.GetRuntimeId() -join '.')}
            }
        }
        [Console]::WriteLine((ConvertTo-Json -InputObject @($rows) -Depth 4 -Compress))
    } catch { [Console]::WriteLine('[]') }
}
