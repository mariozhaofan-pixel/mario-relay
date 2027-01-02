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
$packetView=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::ChatBubbleItemView')
$redMask=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::RedEnvelopeMaskView')
$redCover=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::PayRedEnvelopeCoverView')
$redButton=New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::XButton')
while($null -ne ($operation=[Console]::ReadLine())){
    try {
        $window=$a::FromHandle([IntPtr]$HandleValue)
        $c=$window.Current
        if($p.HasExited -or $c.ProcessId -ne $OwnerProcess -or $c.NativeWindowHandle -ne $HandleValue){exit 3}
        # A live Qt window can temporarily expose only its Win32 host.
        # Keep this reader idle and re-query the same window on the next operation.
        if($c.ClassName -ceq 'Qt51514QWindowIcon' -and $c.FrameworkId -ceq 'Win32'){
            [Console]::WriteLine('[]')
            continue
        }
        if($c.ClassName -cne 'mmui::ChatSingleWindow'){exit 3}
        if($operation -match '^packet-detail ([0-9]+)$'){
            $handle=[long]$Matches[1]
            $detail=$a::FromHandle([IntPtr]$handle)
            $d=$detail.Current
            if($d.ProcessId -ne $OwnerProcess -or $d.NativeWindowHandle -ne $handle -or $d.IsOffscreen -or
                $d.ClassName -cnotin @('mmui::PayRedEnvelopDetailWindow','mmui::PayRedEnvelopeDetailWindow')){throw 'not packet detail'}
            $scope=[System.Windows.Automation.TreeScope]::Descendants
            $info=$detail.FindFirst($scope,(New-Object System.Windows.Automation.PropertyCondition($a::ClassNameProperty,'mmui::PayRedEnvelopeDetailView')))
            if(!$info -or $info.Current.IsOffscreen -or $info.Current.ProcessId -ne $OwnerProcess){throw 'detail changed'}
            [Console]::WriteLine('{"detail":true}')
            continue
        }
        if($operation -eq 'packet-panel'){
            $scope=[System.Windows.Automation.TreeScope]::Descendants
            $mask=$window.FindFirst($scope,$redMask)
            $reply=@{visible=$false}
            if($mask -and !$mask.Current.IsOffscreen -and $mask.Current.ProcessId -eq $OwnerProcess){
                $reply.visible=$true
                $cover=$window.FindFirst($scope,$redCover)
                if($cover -and !$cover.Current.IsOffscreen -and $cover.Current.ProcessId -eq $OwnerProcess){
                    $reply.cover=$true
                    $reply.id=($cover.GetRuntimeId() -join '.')
                    $panel=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($cover)
                    $inside=$cover.Current.BoundingRectangle
                    if($panel.Current.ClassName -ceq 'mmui::XView'){
                        foreach($node in $panel.FindAll($scope,$redButton)){
                            $b=$node.Current
                            if($b.ProcessId -ne $OwnerProcess -or $b.IsOffscreen -or !$b.IsEnabled -or
                               $b.ControlType -ne [System.Windows.Automation.ControlType]::Button){continue}
                            $box=$b.BoundingRectangle
                            $x=$box.Left+$box.Width/2
                            $y=$box.Top+$box.Height/2
                            $point=@{x=[int]($x-$c.BoundingRectangle.Left);y=[int]($y-$c.BoundingRectangle.Top)}
                            if($inside.Contains($x,$y) -and $b.Name -cin @('拆开','拆開','開','开','Open') -and
                               $box.Width -ge 48 -and $box.Width -le 120 -and [math]::Abs($box.Width-$box.Height) -le 3){
                                $reply.open=$point
                            }elseif($y -gt $inside.Bottom -and $b.Name -cin @('关闭','關閉','Close')){
                                $reply.close=$point
                            }
                        }
                    }
                }
            }
            [Console]::WriteLine((ConvertTo-Json -InputObject $reply -Depth 4 -Compress))
            continue
        }
        if($operation -eq 'packets'){
            $cards=@()
            foreach($item in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants,$packetView)){
                $s=$item.Current
                if($s.ProcessId -ne $OwnerProcess -or $s.IsOffscreen -or !$s.IsEnabled -or
                   $s.ControlType -ne [System.Windows.Automation.ControlType]::ListItem -or
                   !$s.AutomationId.EndsWith('chat_bubble_item_view') -or
                   $s.Name -cnotmatch '(?:^|\s)(?:微信红包|微信紅包|WeChat Red Packet|WeChat Red Envelope)\s*$'){continue}
                $id=$item.GetRuntimeId() -join '.'
                $claimed=$s.Name -cmatch '\s(?:已领取|已領取|Claimed|Opened)\s(?:微信红包|微信紅包|WeChat Red Packet|WeChat Red Envelope)\s*$'
                $done=$claimed -or $s.Name -match '\s(?:已领完|已領完|已被领完|已被領完|已抢完|已搶完|已过期|已過期|已失效|已退回|Expired|Fully claimed)\s'
                $mobile=$s.Name -match '在手机|在手機|用手机|用手機|on your phone'
                $y=[int]($s.BoundingRectangle.Top-$c.BoundingRectangle.Top)
                $h=[int]$s.BoundingRectangle.Height
                $cards+=[pscustomobject]@{id=$id;y=$y;h=$h;done=$done;claimed=$claimed;mobile=$mobile}
            }
            [Console]::WriteLine((ConvertTo-Json -InputObject @{cards=$cards} -Depth 4 -Compress))
            continue
        }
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
