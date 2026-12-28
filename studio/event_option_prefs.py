# -*- coding: utf-8 -*-
"""事件选项偏好（PR9）：独立于评分表的偏好配置，预设选项评分=100、其余=0，走评分系统分高优先。

- 事件表 SINGLE_EVENT_TABLE（25 单次）/ TREE_EVENT_TABLE（3 树状）沿用旧版「事件选项」页面，
  选项标题与《赠礼节点选择评分表.xlsx》「福袋事件」sheet 的真实【标题】一致，
  因此 agent 侧 _fubai_options 的 pick 键可直接命中，无需别名映射。
- 偏好配置存 studio/event_option_prefs.json：{"single": {事件短名: 选项标题},
  "tree": {事件短名: {"r1": 标题, "r2": 标题, ...}}, "presets": {槽位: {...}}}。
- 语义：预设的选项记 100 分、同事件其余选项记 0 分，agent 侧 22_event_pref 模块
  按分高优先把预设项排到最前；未预设的事件完全不动评分表原有分值。
"""
import json
import os
import time

STUDIO = os.path.dirname(os.path.abspath(__file__))
PREFS_PATH = os.path.join(STUDIO, "event_option_prefs.json")
PRESET_SLOTS = 3
PREF_SCORE = 100
OTHER_SCORE = 0

SINGLE_EVENT_TABLE = [
  {
    "key": "gzjz",
    "label": "甘宁 · 造船大业",
    "opts": [
      "出钱",
      "出力",
      "不关我事"
    ],
    "descs": [
      "太平百钱 - 15，速度 + 4",
      "每场战斗结束后，体力 - 1，持续 3 场，之后速度 + 4",
      "速度 + 2"
    ],
    "kws": [
      "出钱",
      "出力",
      "不关我事"
    ],
    "event": "造船大业"
  },
  {
    "key": "cwz",
    "label": "蔡文姬 · 盗贼作祟",
    "opts": [
      "帮忙追捕",
      "帮忙报官",
      "无视"
    ],
    "descs": [
      "体力 - 2，获得蔡文姬武将牌",
      "速度 - 2，战法伤害 + 1",
      "速度 + 4，每场战斗结束后，失去 5 太平百钱，持续 3 场"
    ],
    "kws": [
      "帮忙追捕",
      "帮忙报官",
      "无视"
    ],
    "event": "盗贼作祟"
  },
  {
    "key": "zyx",
    "label": "周瑜 · 琴弦裂帛",
    "opts": [
      "渡江送信",
      "拆信偷看",
      "假意应允"
    ],
    "descs": [
      "速度 + 2，失去 10 太平百钱",
      "速度 - 1，添加 2 张易至牌堆",
      "速度 + 4，删除牌堆中 8 张火属性牌"
    ],
    "kws": [
      "渡江送信",
      "拆信偷看",
      "假意应允"
    ],
    "event": "琴弦裂帛"
  },
  {
    "key": "fsz",
    "label": "扶苏 · 世子之争",
    "opts": [
      "兴兵夺权",
      "远逃海外",
      "静待时机"
    ],
    "descs": [
      "扶苏加入并肩作战，与极强的赵高战斗，战斗结束后，所有属性 + 2",
      "速度 + 4，杀的伤害 - 2，战法伤害 + 1",
      "每场战斗结束时，若你的体力值 > 15，与赵高战斗，战斗结束后，所有属性 + 1，删除此效果"
    ],
    "kws": [
      "兴兵夺权",
      "远逃海外",
      "静待时机"
    ],
    "event": "世子之争"
  },
  {
    "key": "fzh",
    "label": "范增 · 鸿门执剑",
    "opts": [
      "啊？我？",
      "说干就干",
      "赶紧溜走"
    ],
    "descs": [
      "战法增伤 + 2，随机删除牌堆中 6 张行动牌",
      "增强 6 张装备，与刘邦樊哙战斗",
      "速度 + 3。3 场战斗后，与项羽范增战斗"
    ],
    "kws": [
      "啊？我？",
      "说干就干",
      "赶紧溜走"
    ],
    "event": "鸿门执剑"
  },
  {
    "key": "heo",
    "label": "韩娥 · 余音绕梁",
    "opts": [
      "恳请放歌退敌",
      "另寻他法",
      "献己为质保她平安"
    ],
    "descs": [
      "杀的伤害 + 2。接下来的 3 场战斗中，你打出行动牌后，随机弃置 2 张牌",
      "失去一半太平百钱，速度 + 3",
      "体力上限 - 3，3 场战斗后，韩娥加入并肩作战"
    ],
    "kws": [
      "恳请放歌退敌",
      "另寻他法",
      "献己为质保她平安"
    ],
    "event": "余音绕梁"
  },
  {
    "key": "gjz",
    "label": "郭嘉 · 醉酒奉孝",
    "opts": [
      "请他喝酒",
      "表示质疑",
      "一口回绝"
    ],
    "descs": [
      "失去 8 太平百钱，添加 1 张郭嘉武将牌至牌堆",
      "将牌堆中 2 张战法牌替换为行动牌",
      "速度 + 2"
    ],
    "kws": [
      "请他喝酒",
      "表示质疑",
      "一口回绝"
    ],
    "event": "醉酒奉孝"
  },
  {
    "key": "zyl",
    "label": "赵云 · 长坂孤灯",
    "opts": [
      "捂住他的嘴",
      "从密道撤离",
      "引开追兵"
    ],
    "descs": [
      "速度 + 1。3 场战斗后，获得赵云武将牌",
      "速度 + 2",
      "与曹操，张郃战斗。战斗结束后，获得赵云信物"
    ],
    "kws": [
      "捂住他的嘴",
      "从密道撤离",
      "引开追兵"
    ],
    "event": "长坂孤灯"
  },
  {
    "key": "zfy",
    "label": "张飞 · 战前痛饮",
    "opts": [
      "好心规劝",
      "连夜离开",
      "大喝一场"
    ],
    "descs": [
      "删除牌堆 2 张闪，获得张飞武将牌",
      "获得 1 个行囊",
      "回复 1 点体力。每场战斗结束后，速度 + 1，持续 2 场"
    ],
    "kws": [
      "好心规劝",
      "连夜离开",
      "大喝一场"
    ],
    "event": "战前痛饮"
  },
  {
    "key": "lsg",
    "label": "李斯 · 治国之道",
    "opts": [
      "法",
      "仁",
      "武"
    ],
    "descs": [
      "李斯加入并肩作战",
      "将杀的伤害全部转移至战法伤害",
      "杀的伤害 + 2。每场战斗结束后，手牌上限 - 1，持续 3 场"
    ],
    "kws": [
      "法",
      "仁",
      "武"
    ],
    "event": "治国之道"
  },
  {
    "key": "csg",
    "label": "陈胜 · 篝火狐鸣",
    "opts": [
      "悄悄靠近",
      "大声恐吓",
      "继续休息"
    ],
    "descs": [
      "添加 2 张狐鸣至牌堆，获得 30 太平百钱",
      "战法增伤 - 1，杀的伤害 + 1",
      "随机删除牌堆 2 张牌，回复 1 点体力"
    ],
    "kws": [
      "悄悄靠近",
      "大声恐吓",
      "继续休息"
    ],
    "event": "篝火狐鸣"
  },
  {
    "key": "ybq",
    "label": "英布 · 遭遇黥布",
    "opts": [
      "躲在暗处",
      "正面交锋",
      "交个朋友"
    ],
    "descs": [
      "战法增伤 + 1",
      "杀的伤害 + 1，与更强的英布战斗",
      "删除牌堆中全部休养生息，英布并肩作战"
    ],
    "kws": [
      "躲在暗处",
      "正面交锋",
      "交个朋友"
    ],
    "event": "遭遇黥布"
  },
  {
    "key": "xyg",
    "label": "项羽 · 垓下去留",
    "opts": [
      "答应离开",
      "坚持留下",
      "再等等看"
    ],
    "descs": [
      "将杀的伤害翻倍并随机转移到其他属性",
      "杀的伤害 + 1，与更强的刘邦战斗",
      "将速度随机转移到其他属性"
    ],
    "kws": [
      "答应离开",
      "坚持留下",
      "再等等看"
    ],
    "event": "垓下去留"
  },
  {
    "key": "ccj",
    "label": "曹操 · 奸雄相邀",
    "opts": [
      "一口答应",
      "谈谈条件",
      "婉拒了哈"
    ],
    "descs": [
      "获得 1 个曹操信物，8 场战斗结束后，失去 1 个曹操信物",
      "获得 30 太平百钱，8 场战斗结束后，失去 30 太平百钱",
      "每场战斗结束后，随机添加 1 张武将牌进入牌堆，持续 3 场"
    ],
    "kws": [
      "一口答应",
      "谈谈条件",
      "婉拒了哈"
    ],
    "event": "奸雄相邀"
  },
  {
    "key": "cpq",
    "label": "陈平 · 重金买计",
    "opts": [
      "忍痛散财",
      "讨价还价",
      "另寻他人"
    ],
    "descs": [
      "失去 40 太平百钱，添加陈平六张专属战法牌至牌堆",
      "每场战斗结束后，添加 1 张陈平专属战法牌至牌堆并失去 5 太平百钱，持续 6 场",
      "两场战斗后，添加张良的太公六韬至牌堆"
    ],
    "kws": [
      "忍痛散财",
      "讨价还价",
      "另寻他人"
    ],
    "event": "重金买计"
  },
  {
    "key": "wyf",
    "label": "王异 · 复仇烛火",
    "opts": [
      "承诺完成",
      "从长计议",
      "向官府告发"
    ],
    "descs": [
      "复制并添加牌堆中全部行动牌至牌堆",
      "每场战斗结束后，添加 1 张杀进牌堆，持续 10 场",
      "随机删除牌堆 8 张牌"
    ],
    "kws": [
      "承诺完成",
      "从长计议",
      "向官府告发"
    ],
    "event": "复仇烛火"
  },
  {
    "key": "dqt",
    "label": "大乔 · 铜雀春深",
    "opts": [
      "英雄救美",
      "袖手旁观",
      "告诉曹操"
    ],
    "descs": [
      "获得等同于牌堆中水属性牌数量一半的太平百钱，与曹操战斗",
      "随机删除牌堆中 8 张水属性牌",
      "杀的伤害 - 1，添加大乔武将牌至牌堆"
    ],
    "kws": [
      "英雄救美",
      "袖手旁观",
      "告诉曹操"
    ],
    "event": "铜雀春深"
  },
  {
    "key": "xlj",
    "label": "信陵君 · 虎符在手",
    "opts": [
      "杀帅夺军",
      "晓之以理",
      "威逼利诱"
    ],
    "descs": [
      "失去 2 点体力，复制牌堆中的 8 张装备牌",
      "速度 - 2，复制牌堆中的 8 张战法牌",
      "50% 消耗 6 太平百钱，50% 失去 2 点随机属性。复制牌堆中 8 张行动牌"
    ],
    "kws": [
      "杀帅夺军",
      "晓之以理",
      "威逼利诱"
    ],
    "event": "虎符在手"
  },
  {
    "key": "lby",
    "label": "吕布 · 辕门射戟",
    "opts": [
      "同意赌约",
      "拒绝接受",
      "干扰射箭"
    ],
    "descs": [
      "随机 2 个战役属性 + 1",
      "与吕布战斗。战斗结束后，获得吕布武将牌",
      "与张辽战斗。战斗结束后，获得张辽武将牌"
    ],
    "kws": [
      "同意赌约",
      "拒绝接受",
      "干扰射箭"
    ],
    "event": "辕门射戟"
  },
  {
    "key": "rjf",
    "label": "如姬 · 窃符事泄",
    "opts": [
      "让她离开",
      "向魏王揭发",
      "夺走兵符"
    ],
    "descs": [
      "3 场战斗结束后，如姬加入并肩作战",
      "添加 1 张魏虎符至牌堆，两场战斗结束后，删除牌堆中的 1 张魏虎符与随机两张牌",
      "与如姬，信陵君战斗，战斗胜利后添加 1 张魏虎符至牌堆"
    ],
    "kws": [
      "让她离开",
      "向魏王揭发",
      "夺走兵符"
    ],
    "event": "窃符事泄"
  },
  {
    "key": "zjt",
    "label": "张角 · 天公作法",
    "opts": [
      "欣然接受",
      "拒绝迷信",
      "报告朝廷"
    ],
    "descs": [
      "各添加 2 张符水至你与敌方牌堆，回复 2 点体力",
      "将牌堆中所有无类型牌转化为行动牌",
      "与张角、张梁、张宝战斗，战斗后获得这些角色的武将牌"
    ],
    "kws": [
      "欣然接受",
      "拒绝迷信",
      "报告朝廷"
    ],
    "event": "天公作法"
  },
  {
    "key": "gnj",
    "label": "甘宁 · 锦帆夜渡",
    "opts": [
      "搜查船只",
      "隐瞒消息",
      "引开敌船"
    ],
    "descs": [
      "删除牌堆 2 张防具牌，增强牌堆 4 张装备牌",
      "战法伤害 + 1，下场战斗结束后，失去 2 点体力",
      "与曹操战斗，战斗结束后获得甘宁武将牌"
    ],
    "kws": [
      "搜查船只",
      "隐瞒消息",
      "引开敌船"
    ],
    "event": "锦帆夜渡"
  },
  {
    "key": "lpj",
    "label": "廉颇 · 老将之忧",
    "opts": [
      "大吃大喝",
      "披甲上阵",
      "上书陈词"
    ],
    "descs": [
      "添加 2 张桃与 2 张酒至牌堆",
      "随机添加 4 张装备牌至牌堆",
      "获得 40 太平百钱，杀的伤害 - 1"
    ],
    "kws": [
      "大吃大喝",
      "披甲上阵",
      "上书陈词"
    ],
    "event": "老将之忧"
  },
  {
    "key": "zgl",
    "label": "诸葛亮 · 三顾茅庐",
    "opts": [
      "再等等吧",
      "另请高明",
      "试图叫醒"
    ],
    "descs": [
      "速度 - 4，获得诸葛亮信物",
      "速度 - 2，获得陈宫武将牌",
      "随机删除牌堆中 2 张战法牌，获得诸葛亮武将牌"
    ],
    "kws": [
      "再等等吧",
      "另请高明",
      "试图叫醒"
    ],
    "event": "三顾茅庐"
  },
  {
    "key": "lxh",
    "label": "陆逊 · 火噬连营",
    "opts": [
      "按原计划点火",
      "另谋他策",
      "逆风突袭"
    ],
    "descs": [
      "失去 2 点体力，添加 2 张烈火焚城进牌堆",
      "添加 1 张七星祭风进牌堆",
      "删除牌堆中 4 张火属性牌，添加 2 张夺粮劫营进牌堆"
    ],
    "kws": [
      "按原计划点火",
      "另谋他策",
      "逆风突袭"
    ],
    "event": "火噬连营"
  }
]

TREE_EVENT_TABLE = [
  {
    "key": "shrj",
    "label": "蜀汉二杰",
    "tag": "张飞",
    "opts": [
      "还是走吧",
      "看看热闹",
      "上前调解"
    ],
    "descs": [
      "速度 + 1，删除牌堆中 1 张青龙偃月刀和 1 张丈八蛇矛",
      "速度 - 1，随机添加 2 张牌至牌堆",
      "速度 - 2"
    ],
    "r1": [
      {
        "name": "还是走吧",
        "desc": "速度 + 1，删除牌堆中 1 张青龙偃月刀和 1 张丈八蛇矛",
        "r2": [
          {
            "name": "连夜抓紧赶路",
            "desc": "速度 + 1，随机删除牌堆中 2 张战法牌",
            "r3": [
              {
                "name": "给钱就给钱吧",
                "desc": "速度 + 10，失去全部太平百钱"
              },
              {
                "name": "要钱没有，要命一条",
                "desc": "杀的伤害 + 2（战斗关）"
              },
              {
                "name": "装疯卖傻",
                "desc": "将牌堆中的全部行动牌转化为随机战法牌，将战法伤害全部转移到杀的伤害"
              }
            ]
          },
          {
            "name": "找个客栈休息",
            "desc": "失去 5 太平百钱，体力 + 2",
            "r3": [
              {
                "name": "质问是谁",
                "desc": "杀的伤害 + 2 （战斗关）"
              },
              {
                "name": "佯装睡着",
                "desc": "战法伤害 + 4，失去全部太平百钱"
              },
              {
                "name": "原地求饶",
                "desc": "杀的伤害随机分配到其他属性，失去一半太平百钱"
              }
            ]
          },
          {
            "name": "去喝一杯再说",
            "desc": "失去 5 太平百钱，添加 3 张酒至牌堆",
            "r3": []
          }
        ]
      },
      {
        "name": "看看热闹",
        "desc": "速度 - 1，随机添加 2 张牌至牌堆",
        "r2": [
          {
            "name": "说走就走",
            "desc": "速度 - 1，添加 2 张酒至牌堆",
            "r3": [
              {
                "name": "猪肉",
                "desc": "战法增伤 - 1，获得张飞信物"
              },
              {
                "name": "绿豆",
                "desc": "获得关羽信物 （战斗关）"
              },
              {
                "name": "都好吃",
                "desc": "随机添加 1 张武将牌至牌堆"
              }
            ]
          },
          {
            "name": "着急赶路",
            "desc": "速度 + 2，体力 - 1",
            "r3": []
          },
          {
            "name": "不会喝酒",
            "desc": "删除牌堆中 5 张杀",
            "r3": []
          }
        ]
      },
      {
        "name": "上前调解",
        "desc": "速度 - 2",
        "r2": [
          {
            "name": "溜之大吉",
            "desc": "获得 1 个行囊",
            "r3": []
          },
          {
            "name": "苦口婆心",
            "desc": "战法增伤 + 2 （战斗关）",
            "r3": []
          },
          {
            "name": "严厉斥责",
            "desc": "初始手牌 + 2",
            "r3": []
          }
        ]
      }
    ]
  },
  {
    "key": "xrlf",
    "label": "仙人来访",
    "tag": "左慈",
    "opts": [
      "向他请教",
      "将信将疑",
      "不予搭理"
    ],
    "descs": [
      "添加 1 张易至牌堆",
      "添加 2 张杀至牌堆",
      "速度 + 1"
    ],
    "r1": [
      {
        "name": "向他请教",
        "desc": "添加 1 张易至牌堆",
        "r2": [
          {
            "name": "给他钱财",
            "desc": "消耗 8 太平百钱，随机添加 1 张武将牌至牌堆",
            "r3": [
              {
                "name": "七十二变",
                "desc": "将牌堆中的行动、战法、装备牌全部转化为同类型的随机牌"
              },
              {
                "name": "兵书兵法",
                "desc": "获得技能锦囊妙计，3 场战斗后，失去此技能"
              },
              {
                "name": "隔空取物",
                "desc": "添加 6 张多多益善至牌堆"
              }
            ]
          },
          {
            "name": "帮他办事",
            "desc": "速度 - 2，随机添加每个类型的牌各 1 张至牌堆",
            "r3": [
              {
                "name": "引开军士",
                "desc": "速度 - 4，获得左慈信物"
              },
              {
                "name": "不关我事",
                "desc": "速度 + 4，删除牌堆中每个类型的牌各 1 张"
              },
              {
                "name": "上前阻拦",
                "desc": "杀的伤害 + 1，战法伤害 + 1 （战斗关）"
              }
            ]
          },
          {
            "name": "给他一拳",
            "desc": "杀的伤害 + 2，战法伤害 - 1 （战斗关）",
            "r3": []
          }
        ]
      },
      {
        "name": "将信将疑",
        "desc": "添加 2 张杀至牌堆",
        "r2": [
          {
            "name": "接受",
            "desc": "下场战斗胜利后，获得左慈武将牌 （战斗关）",
            "r3": []
          },
          {
            "name": "拒绝",
            "desc": "添加 8 张闪至牌堆",
            "r3": []
          },
          {
            "name": "让我想想",
            "desc": "速度 - 1，手牌上限 + 2",
            "r3": [
              {
                "name": "报告官兵",
                "desc": "随机删除牌堆中 1-49 张牌，获得等量太平百钱"
              },
              {
                "name": "就此别过",
                "desc": "随机失去仓库中 1 个信物，获得 1 个行囊"
              }
            ]
          }
        ]
      },
      {
        "name": "不予搭理",
        "desc": "速度 + 1",
        "r2": [
          {
            "name": "径直离去",
            "desc": "速度 + 2，每场战斗结束后，速度 + 1，持续 2 场战斗",
            "r3": []
          },
          {
            "name": "偷偷观察",
            "desc": "添加 4 张识破至牌堆",
            "r3": [
              {
                "name": "天地之理",
                "desc": "随机删除仓库里 2 个信物，获得左慈信物"
              },
              {
                "name": "人间之事",
                "desc": "获得等同于你本局游戏受到过伤害次数的太平百钱"
              }
            ]
          },
          {
            "name": "找人调查",
            "desc": "增强牌堆中 8 张战法牌",
            "r3": []
          }
        ]
      }
    ]
  },
  {
    "key": "hjjs",
    "label": "汉家集市",
    "tag": "刘邦/刘备",
    "opts": [
      "一双草鞋",
      "一块白蛇皮",
      "一个空摊子"
    ],
    "descs": [
      "添加 1 张杀至牌堆",
      "删除牌堆中 2 张水属性牌",
      "无事发生"
    ],
    "r1": [
      {
        "name": "一双草鞋",
        "desc": "添加 1 张杀至牌堆",
        "r2": [
          {
            "name": "与他攀谈",
            "desc": "随机从杀、闪、桃、怒、易中获得 2 张牌",
            "r3": [
              {
                "name": "一口答应",
                "desc": "刘备加入并肩作战，3 场战斗后，与孙权、曹操战斗"
              },
              {
                "name": "骗傻子呢",
                "desc": "添加 4 张识破至牌堆，与更强的刘备战斗 （战斗关）"
              },
              {
                "name": "试探一下",
                "desc": "添加 3 张调兵遣将至牌堆及敌方牌堆"
              }
            ]
          },
          {
            "name": "买一双鞋",
            "desc": "失去 8 太平百钱，速度 + 3",
            "r3": []
          },
          {
            "name": "还是走吧",
            "desc": "速度 + 1",
            "r3": []
          }
        ]
      },
      {
        "name": "一块白蛇皮",
        "desc": "删除牌堆中 2 张水属性牌",
        "r2": [
          {
            "name": "一掷千金",
            "desc": "失去全部太平百钱，获得技能斩蛇起义",
            "r3": [
              {
                "name": "药材",
                "desc": "失去技能斩蛇起义，体力上限 + 4，添加 8 张桃至牌堆"
              },
              {
                "name": "腰带",
                "desc": "速度 + 4，与项羽、曹操、曹丕战斗（战斗关）"
              },
              {
                "name": "鼓面",
                "desc": "失去技能斩蛇起义，所有战役属性 + 1"
              }
            ]
          },
          {
            "name": "讨价还价",
            "desc": "失去一半太平百钱，获得技能斩蛇起义，三场战斗后，失去此技能",
            "r3": [
              {
                "name": "哄鬼呢你",
                "desc": "与更强的刘邦战斗，战斗结束后，添加 1 张传国玉玺至牌堆（战斗关）"
              },
              {
                "name": "往细了说",
                "desc": "失去全部太平百钱，获得技能斩蛇起义"
              },
              {
                "name": "径直离去",
                "desc": "速度 + 2"
              }
            ]
          },
          {
            "name": "不如硬抢",
            "desc": "与更强的刘邦战斗，战斗胜利后，获得技能约法三章 （战斗关）",
            "r3": []
          }
        ]
      },
      {
        "name": "一个空摊子",
        "desc": "无事发生",
        "r2": [
          {
            "name": "你这里有什么",
            "desc": "失去 2 点体力",
            "r3": [
              {
                "name": "竟敢耍我",
                "desc": "与刘禅、姜维战斗，战斗结束后，杀的伤害 + 2 （战斗关）"
              },
              {
                "name": "无语离开",
                "desc": "体力上限 + 2，回复 4 点体力"
              },
              {
                "name": "动手搜查",
                "desc": "杀的伤害 + 1，删除牌堆中全部杀，添加 15 张火杀进入牌堆"
              }
            ]
          },
          {
            "name": "这就是我要的",
            "desc": "失去全部太平百钱，之后获得太平百钱时，翻倍",
            "r3": []
          },
          {
            "name": "要这最值钱的",
            "desc": "无事发生",
            "r3": []
          }
        ]
      }
    ]
  }
]

_SINGLE_BY_EVENT = {r["event"]: r for r in SINGLE_EVENT_TABLE}
_TREE_BY_EVENT = {r["label"]: r for r in TREE_EVENT_TABLE}


def _blank():
    return {"single": {}, "tree": {}, "presets": {}}


def _norm_single(raw):
    """单次偏好：{事件短名: 选项标题}，仅保留已知事件与该事件合法选项。"""
    out = {}
    if not isinstance(raw, dict):
        return out
    for ev, opt in raw.items():
        row = _SINGLE_BY_EVENT.get(ev)
        if row and isinstance(opt, str) and opt in row["opts"]:
            out[ev] = opt
    return out


def _norm_tree(raw):
    """树状偏好：{事件短名: {r1: 标题, r2: 标题, r3: 标题}}，按分支路径校验合法性。"""
    out = {}
    if not isinstance(raw, dict):
        return out
    for ev, cfg in raw.items():
        if not isinstance(cfg, dict):
            continue
        row = _TREE_BY_EVENT.get(ev)
        if not row:
            continue
        rounds = {}
        cur = row["r1"]
        child_key = {"r1": "r2", "r2": "r3"}  # 第1轮的子列表是 r2，第2轮的子列表是 r3
        for rnd in ("r1", "r2", "r3"):
            pick = cfg.get(rnd)
            if not isinstance(pick, str):
                break
            hit = next((n for n in cur if n.get("name") == pick), None)
            if hit is None:
                break
            rounds[rnd] = pick
            cur = hit.get(child_key[rnd], []) if rnd in child_key else []
            if not cur:
                break
        if rounds:
            out[ev] = rounds
    return out


def load_prefs():
    """读偏好配置；文件缺失或损坏时返回空配置。"""
    try:
        with open(PREFS_PATH, encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _blank()
        return {
            "single": _norm_single(data.get("single")),
            "tree": _norm_tree(data.get("tree")),
            "presets": data.get("presets") if isinstance(data.get("presets"), dict) else {},
        }
    except (OSError, ValueError):
        return _blank()


def _atomic_write(data):
    tmp = PREFS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PREFS_PATH)


def _norm_presets(raw):
    """归一化导入的 3 套偏好预设槽位：{slot: {name, single, tree, saved_at}}。"""
    out = {}
    if not isinstance(raw, dict):
        return out
    for slot in range(1, PRESET_SLOTS + 1):
        p = raw.get(str(slot)) or raw.get(slot)
        if not isinstance(p, dict):
            continue
        s = _norm_single(p.get("single"))
        t = _norm_tree(p.get("tree"))
        name = str(p.get("name") or f"预设 {slot}")[:20]
        if not s and not t and not p.get("name"):
            continue
        out[str(slot)] = {
            "name": name,
            "single": s,
            "tree": t,
            "saved_at": str(p.get("saved_at") or "")[:20],
        }
    return out


def save_prefs(single=None, tree=None, presets=None):
    """整体写回单次/树状偏好与预设（None 表示保持当前值）。"""
    cur = load_prefs()
    if single is not None:
        cur["single"] = _norm_single(single)
    if tree is not None:
        cur["tree"] = _norm_tree(tree)
    if presets is not None:
        cur["presets"] = _norm_presets(presets)
    _atomic_write(cur)
    return cur


def preset_list():
    """3 套偏好预设槽位。"""
    cur = load_prefs()
    rows = []
    for slot in range(1, PRESET_SLOTS + 1):
        p = cur["presets"].get(str(slot)) or {}
        rows.append({
            "slot": slot,
            "name": str(p.get("name") or f"预设 {slot}")[:20],
            "single": _norm_single(p.get("single")),
            "tree": _norm_tree(p.get("tree")),
            "saved_at": p.get("saved_at"),
        })
    return rows


def preset_op(action, slot, name=None, single=None, tree=None):
    """save / apply / delete / rename 偏好预设。"""
    try:
        n = int(slot)
    except (TypeError, ValueError):
        raise ValueError("预设槽位必须是 1~3")
    if n < 1 or n > PRESET_SLOTS:
        raise ValueError("预设槽位必须是 1~3")
    cur = load_prefs()
    key = str(n)
    presets = cur["presets"]
    row = presets.get(key) or {}
    if action == "save":
        s = _norm_single(cur["single"] if single is None else single)
        t = _norm_tree(cur["tree"] if tree is None else tree)
        row = {"name": str(name or row.get("name") or f"预设 {n}")[:20],
               "single": s, "tree": t,
               "saved_at": time.strftime("%m-%d %H:%M")}
        presets[key] = row
    elif action == "rename":
        row["name"] = str(name or row.get("name") or f"预设 {n}")[:20]
        presets[key] = row
    elif action == "apply":
        if not row:
            raise ValueError(f"{row.get('name') or '预设 ' + key} 还没有保存偏好")
        cur["single"] = _norm_single(row.get("single"))
        cur["tree"] = _norm_tree(row.get("tree"))
    elif action == "delete":
        presets.pop(key, None)
    else:
        raise ValueError("未知偏好预设操作：" + str(action))
    _atomic_write(cur)
    return {"prefs": cur, "presets": preset_list()}


def payload():
    """GET /api/event_option_prefs 的返回体。"""
    cur = load_prefs()
    return {
        "ok": True,
        "single_table": SINGLE_EVENT_TABLE,
        "tree_table": TREE_EVENT_TABLE,
        "single": cur["single"],
        "tree": cur["tree"],
        "presets": preset_list(),
        "pref_score": PREF_SCORE,
        "other_score": OTHER_SCORE,
    }
