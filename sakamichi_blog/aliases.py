"""Chinese name, fan nickname, abbreviation, romaji, and variant-kanji resolver."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .models import MemberInfo

# Deduplicated Japanese Shinjitai / Traditional -> Simplified Chinese normalization map
_JP_TO_SC_MAP = str.maketrans({
    "﨑": "崎", "髙": "高", "櫻": "樱", "桜": "樱", "嶋": "岛", "島": "岛",
    "優": "优", "麗": "丽", "愛": "爱", "陽": "阳", "遠": "远", "園": "园",
    "鈴": "铃", "紗": "纱", "実": "实", "實": "实", "尋": "寻", "鶴": "鹤",
    "蔵": "藏", "稲": "稻", "勝": "胜", "黒": "黑", "葉": "叶", "絵": "绘",
    "繪": "绘", "邊": "边", "邉": "边", "辺": "边", "宮": "宫", "塚": "冢",
    "齋": "斋", "齊": "齐", "斉": "齐", "澤": "泽", "沢": "泽", "廣": "广",
    "広": "广", "歩": "步", "穂": "穗", "聡": "聪", "亜": "亚", "恵": "惠",
    "薫": "薰", "涼": "凉", "純": "纯", "華": "华", "東": "东", "萬": "万",
    "國": "国", "學": "学", "濱": "滨", "浜": "滨", "岡": "冈", "倉": "仓",
    "増": "增", "綺": "绮", "樹": "树", "來": "来", "関": "关", "關": "关",
    "響": "响", "楓": "枫", "遙": "遥", "緒": "绪", "聖": "圣", "誠": "诚",
    "龍": "龙", "竜": "龙", "鳳": "凤", "鳥": "鸟", "馬": "马", "魚": "鱼",
    "雲": "云", "風": "风", "飛": "飞", "夢": "梦", "藍": "蓝", "蘭": "兰",
    "蓮": "莲", "織": "织", "綾": "绫", "紘": "纮", "紀": "纪", "結": "结",
    "詩": "诗", "語": "语", "誰": "谁", "謙": "谦", "賀": "贺", "貴": "贵",
    "輝": "辉", "輪": "轮", "達": "达", "運": "运", "銀": "银", "錦": "锦",
    "鏡": "镜", "長": "长", "門": "门", "開": "开", "間": "间", "靜": "静",
    "須": "须", "頭": "头", "願": "愿", "顔": "颜", "館": "馆", "鴻": "鸿",
    "黃": "黄", "峯": "峰", "嶺": "岭", "渕": "渊", "淵": "渊", "湊": "凑",
    "滝": "泷", "瀧": "泷", "瀬": "濑", "瀨": "濑", "應": "应", "応": "应",
    "慶": "庆", "懐": "怀", "懷": "怀", "戦": "战", "戸": "户", "戶": "户",
    "拡": "扩", "摂": "摄", "暁": "晓", "曉": "晓", "暢": "畅", "暦": "历",
    "會": "会", "栄": "荣", "榮": "荣", "條": "条", "楽": "乐", "樂": "乐",
    "権": "权", "權": "权", "横": "横", "橫": "横", "橋": "桥", "機": "机",
    "気": "气", "氣": "气", "浄": "净", "淺": "浅", "満": "满", "滿": "满",
    "済": "济", "濟": "济", "準": "准", "燈": "灯", "焼": "烧", "熱": "热",
    "独": "独", "獣": "兽", "環": "环", "産": "产", "発": "发", "禮": "礼",
    "穏": "稳", "節": "节", "範": "范", "築": "筑", "紅": "红", "紋": "纹",
    "紙": "纸", "絢": "绚", "緑": "绿", "綠": "绿", "維": "维", "網": "网",
    "綿": "绵", "総": "总", "總": "总", "縁": "缘", "緣": "缘", "縄": "绳",
    "縦": "纵", "縫": "缝", "縮": "缩", "聞": "闻", "聴": "听", "聯": "联",
    "艶": "艳", "蒼": "苍", "蛍": "萤", "螢": "萤", "衛": "卫", "装": "装",
    "補": "补", "見": "见", "観": "观", "親": "亲", "覚": "觉", "記": "记",
    "訪": "访", "設": "设", "許": "许", "訳": "译", "詞": "词", "詠": "咏",
    "話": "话", "読": "读", "調": "调", "談": "谈", "講": "讲", "謝": "谢",
    "謹": "谨", "豊": "丰", "豐": "丰", "貝": "贝", "貞": "贞", "資": "资",
    "賞": "赏", "賢": "贤", "質": "质", "賛": "赞", "贈": "赠", "輩": "辈",
    "連": "连", "進": "进", "遊": "游", "過": "过", "適": "适", "選": "选",
    "遼": "辽", "還": "还", "郷": "乡", "針": "针", "鎮": "镇", "鐘": "钟",
    "階": "阶", "際": "际", "隠": "隐", "雛": "雏", "離": "离", "難": "难",
    "電": "电", "霧": "雾", "順": "顺", "預": "预", "領": "领", "頼": "赖",
    "題": "题", "額": "额", "類": "类", "颯": "飒", "飯": "饭", "飲": "饮",
    "飾": "饰", "養": "养", "駿": "骏", "髪": "发", "鮮": "鲜", "鯉": "鲤",
    "鳴": "鸣", "鷲": "鹫", "鷹": "鹰", "黙": "默",
    "納": "纳", "塩": "盐", "僕": "仆",
    "冨": "富", "姫": "姬", "於": "于",
})

# Built-in Chinese display name & popular aliases for active (and key recent) members.
# Keyed by normalized compact Japanese name (spaces removed, JP->SC normalized).
# Format: compact_norm_key -> (chinese_name, [aliases...])
BUILTIN_MEMBER_META: dict[str, tuple[str, list[str]]] = {
    # ==================== 樱坂46 (Sakurazaka46) ====================
    # 二期生
    "远藤光莉": ("远藤光莉", ["光莉", "小光莉", "endohikari", "hikariendo", "hikari", "ytgl"]),
    "大园玲": ("大园玲", ["玲宝", "玲酱", "大园", "小玲", "ozonorei", "reiozono", "zono", "zonocchi", "rei", "ozono", "dyl"]),
    "大沼晶保": ("大沼晶保", ["沼沼", "大沼", "晶保", "onumaakiho", "akihoonuma", "akiho", "onuma", "dnjb"]),
    "幸阪茉里乃": ("幸阪茉里乃", ["茉里乃", "幸阪", "马里诺", "kosakamarino", "marinokosaka", "marino", "kosaka", "xbmln"]),
    "武元唯衣": ("武元唯衣", ["唯衣", "武元", "小武元", "takemotoyui", "yuitakemoto", "yui", "chuke", "takemoto", "wyy"]),
    "田村保乃": ("田村保乃", ["保乃", "保乃酱", "tamurahono", "honotamura", "hono", "honosu", "tamura", "tcbn"]),
    "藤吉夏铃": ("藤吉夏铃", ["夏铃", "卡林", "小夏铃", "fujiyoshikarin", "karinfujiyoshi", "karin", "fujiyoshi", "tjxl"]),
    "增本绮良": ("增本绮良", ["绮良", "增本", "吉良", "masumotokira", "kiramasumoto", "kira", "kirako", "masumoto", "zbql"]),
    "松田里奈": ("松田里奈", ["里奈", "松田", "祭酱", "松田队长", "matsudarina", "rinamatsuda", "matsuri", "rina", "matsuda", "stln"]),
    "森田ひかる": ("森田光", ["森田光", "小光", "光光", "光仔", "森田辉", "moritahikaru", "hikarumorita", "run", "runchan", "hikaru", "morita", "stg"]),
    "守屋丽奈": ("守屋丽奈", ["丽奈", "蕾娜", "丽奈酱", "守屋", "moriyarena", "renamoriya", "renaa", "rena", "moriya", "syln"]),
    "山崎天": ("山崎天", ["天酱", "小天", "天宝", "天队", "山崎天", "yamasakiten", "tenyamasaki", "yamazakiten", "ten", "tenchan", "yamasaki", "sqt"]),
    # 三期生
    "石森璃花": ("石森璃花", ["石森", "璃花", "梨花", "ishimoririka", "rikaishimori", "rika", "ishimori", "smlh"]),
    "远藤理子": ("远藤理子", ["理子", "小理子", "endoriko", "rikoendo", "enriko", "riko", "ytlz"]),
    "小田仓丽奈": ("小田仓丽奈", ["小田仓", "小丽奈", "仓仓", "odakurareina", "reinaodakura", "odakura", "reina", "xtcln"]),
    "小岛凪纱": ("小岛凪纱", ["小岛", "凪纱", "小凪", "kojimanagisa", "nagisakojima", "nagisa", "nagi", "kojima", "xdzs"]),
    "谷口爱季": ("谷口爱季", ["爱季", "谷口", "小爱季", "taniguchiairi", "airitaniguchi", "airi", "taniguchi", "ggaj"]),
    "中岛优月": ("中嶋优月", ["柚子", "优月", "中岛优月", "中嶋", "中岛", "nakashimayuzuki", "yuzukinakashima", "yuzuki", "yuzu", "nakashima", "zdyz"]),
    "的野美青": ("的野美青", ["美青", "美青麻", "的野", "matonomio", "miomatono", "mio", "matono", "dymq"]),
    "向井纯叶": ("向井纯叶", ["纯叶", "向井", "mukaiitoha", "itohamukai", "itoha", "mukai", "xjcy"]),
    "村井优": ("村井优", ["小优", "村井", "优酱", "muraiyu", "yumurai", "yu", "murai", "cjy"]),
    "村山美羽": ("村山美羽", ["美羽", "村山", "穆亚拉", "murayamamiu", "miumurayama", "miu", "murayama", "csmy"]),
    "山下瞳月": ("山下瞳月", ["瞳月", "小瞳月", "月亮", "瞳瞳", "yamashitashizuki", "shizukiyamashita", "shizuki", "shi", "shizukichi", "yamashita", "sxty"]),
    # 四期生
    "浅井恋乃未": ("浅井恋乃未", ["恋乃未", "炼奶", "浅井", "asaikonomi", "konomiasai", "konomi", "konomin", "asai", "qjlnw"]),
    "稻熊ひな": ("稻熊日奈", ["稻熊日奈", "稻熊", "稻熊阳菜", "稻熊雏", "inagumahina", "hinainaguma", "hina", "inaguma", "dxrn"]),
    "胜又春": ("胜又春", ["胜又", "小春", "katsumataharu", "harukatsumata", "haru", "katsumata", "syc"]),
    "佐藤爱樱": ("佐藤爱樱", ["爱樱", "satoneo", "neosato", "neo", "sato", "ztay"]),
    "中川智寻": ("中川智寻", ["中川", "智寻", "nakagawachihiro", "chihironakagawa", "chihiro", "nakagawa", "zczx"]),
    "松本和子": ("松本和子", ["和子", "松本", "matsumotowako", "wakomatsumoto", "wako", "matsumoto", "sbhz"]),
    "目黑阳色": ("目黑阳色", ["目黑", "阳色", "megurohiiro", "hiiromeguro", "hiiro", "meguro", "mhys"]),
    "山川宇衣": ("山川宇衣", ["宇衣", "山川", "yamakawaui", "uiyamakawa", "ui", "yamakawa", "scyy"]),
    "山田桃实": ("山田桃实", ["桃实", "山田", "yamadamomomi", "momomiyamada", "momomi", "yamada", "stts"]),
    # 常见毕业成员（兼容历史搜索）
    "小池美波": ("小池美波", ["美波", "koikeminami", "miichan", "koike"]),
    "上村莉菜": ("上村莉菜", ["莉菜", "小妖精", "uemurarina", "uemura"]),
    "井上梨名": ("井上梨名", ["梨名", "井上", "inouerina", "inoue"]),
    "斋藤冬优花": ("斋藤冬优花", ["冬优花", "saitofuyuka", "fuuchan", "saito"]),

    # ==================== 日向坂46 (Hinatazaka46) ====================
    # 二期生
    "金村美玖": ("金村美玖", ["寿司", "美玖", "小寿司", "金村", "kanemuramiku", "mikukanemura", "osushi", "sushi", "miku", "kanemura", "jcmj"]),
    "小坂菜绪": ("小坂菜绪", ["菜绪", "小鱼", "小坂", "鱼鱼", "直树", "kosakanao", "naokosaka", "kosakana", "nao", "kosaka", "xbcx"]),
    "松田好花": ("松田好花", ["好花", "纳豆", "好花酱", "matsudakonoka", "konokamatsuda", "kono", "konochan", "konoka", "sthh"]),
    "河田阳菜": ("河田阳菜", ["阳菜", "河田", "kawadahina", "kawatahina", "kawada", "ohina"]),
    "富田铃花": ("富田铃花", ["铃花", "富田", "tomitasuzuka", "suzy", "tomita"]),
    # 三期生
    "上村ひなの": ("上村雏乃", ["上村雏乃", "雏乃", "上村", "小雏乃", "kamimurahinano", "hinanokamimura", "hinano", "nano", "kamimura", "sccn"]),
    "高桥未来虹": ("高桥未来虹", ["未来虹", "彩虹", "高桥", "美玖虹", "takahashimikuni", "mikunitakahashi", "mikuni", "mikunin", "takahashi", "gqwlr"]),
    "森本茉莉": ("森本茉莉", ["茉莉", "森本", "天才茉莉", "morimotomarie", "mariemorimoto", "marie", "marimoto", "morimoto", "sbml"]),
    "山口阳世": ("山口阳世", ["阳世", "棒球少女", "山口", "yamaguchiharuyo", "haruyoyamaguchi", "paru", "haruyo", "yamaguchi", "skys"]),
    # 四期生
    "石冢瑶季": ("石冢瑶季", ["瑶季", "石冢", "玉子", "ishizukatamaki", "tamakiishizuka", "tamaki", "tamachan", "ishizuka", "szyj"]),
    "小西夏菜实": ("小西夏菜实", ["小西", "夏菜实", "小西酱", "konishinanami", "nanamikonishi", "nanami", "konishi", "xxxcs"]),
    "清水理央": ("清水理央", ["理央", "清水", "shimizurio", "rioshimizu", "rio", "riotamu", "shimizu", "qslo"]),
    "正源司阳子": ("正源司阳子", ["正源司", "阳子", "小阳子", "shogenjiyoko", "yokoshogenji", "yoko", "shogeko", "shogenji", "zysyz"]),
    "竹内希来里": ("竹内希来里", ["希来里", "竹内", "闪闪", "takeuchikirari", "kiraritakeuchi", "kirari", "kirarin", "takeuchi", "znxll"]),
    "平尾帆夏": ("平尾帆夏", ["平尾", "帆夏", "平尾老师", "hiraohonoka", "honokahirao", "hirao", "honoka", "pwhx"]),
    "平冈海月": ("平冈海月", ["海月", "水母", "平冈", "hiraokamitsuki", "mitsukihiraoka", "mitsuki", "kurage", "hiraoka", "pghy"]),
    "藤嶌果步": ("藤嶌果步", ["果步", "果子", "藤岛果步", "藤嶌", "北海道小熊", "fujishimakaho", "kahofujishima", "kaho", "kahorin", "fujishima", "tdgb"]),
    "宫地すみれ": ("宫地堇", ["宫地堇", "宫地", "堇", "小堇", "紫罗兰", "miyachisumire", "sumiremiyachi", "sumire", "miyachi", "gdj"]),
    "山下叶留花": ("山下叶留花", ["叶留花", "春花", "小春花", "yamashitaharuka", "harukayamashita", "haruka", "haruharu", "sxyhl"]),
    "渡边莉奈": ("渡边莉奈", ["莉奈", "小莉奈", "渡边", "watanaberina", "rinawatanabe", "rina", "rinashi", "watanabe", "dbln"]),
    # 五期生
    "大田美月": ("大田美月", ["美月", "大田", "otamizuki", "mizukiota", "mizuki", "ota", "dtmy"]),
    "大野爱实": ("大野爱实", ["爱实", "大野", "onomanami", "manamiono", "manami", "manamin", "ono", "dyas"]),
    "片山纱希": ("片山纱希", ["纱希", "片山", "katayamasaki", "sakikatayama", "saki", "sakity", "katayama", "pssx"]),
    "藏盛妃那乃": ("藏盛妃那乃", ["妃那乃", "藏盛", "kuramorihinano", "hinanokuramori", "hinanon", "kuramori", "csfnn"]),
    "坂井新奈": ("坂井新奈", ["新奈", "坂井", "sakainiina", "niinasakai", "niina", "niitan", "sakai", "bjxn"]),
    "佐藤优羽": ("佐藤优羽", ["优羽", "satoyu", "yusato", "yu", "ztyy"]),
    "下田衣珠季": ("下田衣珠季", ["衣珠季", "下田", "shimodaizuki", "izukishimoda", "izuki", "izukichi", "shimoda", "xtyzj"]),
    "高井俐香": ("高井俐香", ["俐香", "高井", "takairika", "rikatakai", "rikatan", "takai", "gjlx"]),
    "鹤崎仁香": ("鹤崎仁香", ["仁香", "鹤崎", "tsurusakiniko", "nikotsurusaki", "niko", "nikochan", "tsurusaki", "hqrx"]),
    "松尾樱": ("松尾樱", ["松尾", "松尾樱", "樱酱", "matsuosakura", "sakuramatsuo", "sakura", "sakuchi", "matsuo", "swy"]),
    # 官方吉祥物
    "ポカ": ("波卡(Poka)", ["波卡", "蓝鸟", "poka", "ぽか"]),

    # ==================== 僕が見たかった青空 / 仆青 (Bokuao) ====================
    "青木宙帆": ("青木宙帆", ["宙帆", "青木", "aokiyuho", "yuhoaoki", "yuho", "aoki", "qmzf"]),
    "秋田莉杏": ("秋田莉杏", ["莉杏", "秋田", "akitarian", "rianakita", "rian", "akita", "qtlx"]),
    "安纳苍衣": ("安纳苍衣", ["苍衣", "安纳", "小苍", "annoaoi", "aoianno", "aoi", "aochan", "anno", "ancy"]),
    "伊藤ゆず": ("伊藤柚子", ["伊藤柚子", "柚子", "伊藤", "itoyuzu", "yuzuito", "yuzu", "ito", "ytyz"]),
    "今井优希": ("今井优希", ["优希", "今井", "imaiyuki", "yukiimai", "yuki", "imai", "jjyx"]),
    "岩本理瑚": ("岩本理瑚", ["理瑚", "岩本", "iwamotoriko", "rikoiwamoto", "riko", "iwamoto", "yblh"]),
    "金泽亚美": ("金泽亚美", ["亚美", "金泽", "kanazawaami", "amikanazawa", "ami", "kanazawa", "jzym"]),
    "木下蓝": ("木下蓝", ["木下", "小蓝", "kinoshitaai", "aikinoshita", "ai", "kinoshita", "mxl"]),
    "工藤唯爱": ("工藤唯爱", ["唯爱", "工藤", "kudoyua", "yuakudo", "yua", "kudo", "gtwa"]),
    "盐釜菜那": ("盐釜菜那", ["菜那", "盐釜", "shiogamanana", "nanashiogama", "nana", "shiogama", "yfcn"]),
    "杉浦英恋": ("杉浦英恋", ["英恋", "杉浦", "sugiuraeren", "erensugiura", "eren", "sugiura", "spyl"]),
    "须永心海": ("须永心海", ["心海", "须永", "sunagamiuna", "miunasunaga", "miuna", "sunaga", "xyxh"]),
    "西森杏弥": ("西森杏弥", ["杏弥", "西森", "nishimoriaya", "ayanishimori", "aya", "nishimori", "xsxm"]),
    "萩原心花": ("萩原心花", ["心花", "萩原", "hagiwarakokoka", "kokokahagiwara", "kokoka", "hagiwara", "qyxh"]),
    "长谷川稀未": ("长谷川稀未", ["稀未", "长谷川", "hasegawahitomi", "hitomihasegawa", "hitomi", "hitomin", "hasegawa", "cgczw"]),
    "早崎すずき": ("早崎铃木", ["早崎铃木", "早崎", "铃木", "hayasakisuzuki", "suzukihayasaki", "suzuki", "suzu", "hayasaki", "zqlm"]),
    "宫腰友里亚": ("宫腰友里亚", ["友里亚", "宫腰", "miyakoshiyuria", "yuriamiyakoshi", "yuria", "miyakoshi", "gyyla"]),
    "八重樫美伊咲": ("八重樫美伊咲", ["美伊咲", "八重樫", "yaegashimiisa", "miisayaegashi", "miisa", "yaegashi", "bcjmys"]),
    "八木仁爱": ("八木仁爱", ["仁爱", "八木", "小八木", "yagitoa", "toayagi", "toa", "yagi", "bmra"]),
    "柳堀花怜": ("柳堀花怜", ["花怜", "柳堀", "yanagihorikaren", "karenyanagihori", "karen", "yanagihori", "lkhl"]),
    "吉本此那": ("吉本此那", ["此那", "吉本", "yoshimotococona", "coconayoshimoto", "cocona", "yoshimoto", "jbcn"]),

    # ==================== 乃木坂46 (Nogizaka46) ====================
    # 三期生
    "伊藤理々杏": ("伊藤理理杏", ["理理杏", "理々杏", "伊藤理理杏", "itoriria", "ririaito", "riria", "ririan", "ytlla"]),
    "岩本莲加": ("岩本莲加", ["莲加", "莲糖", "岩本", "iwamotorenka", "renkaiwamoto", "renka", "rentan", "yblj"]),
    # 四期生
    "远藤さくら": ("远藤樱", ["远藤樱", "小樱", "樱酱", "远藤", "endosakura", "sakuraendo", "endou", "sakuchan", "sakura", "yty"]),
    "贺喜遥香": ("贺喜遥香", ["贺喜", "遥香", "喜子", "kakiharuka", "harukakaki", "kakki", "kaki", "hxyx"]),
    "金川纱耶": ("金川纱耶", ["纱耶", "金川", "羊", "kanagawasaya", "sayakanagawa", "yanchan", "saya", "kanagawa", "jcsy"]),
    "黑见明香": ("黑见明香", ["黑见", "明香", "kuromiharuka", "harukakuromi", "kuromi", "kuromin", "hjmx"]),
    "柴田柚菜": ("柴田柚菜", ["柚菜", "柴田", "shibatayuna", "yunashibata", "yuna", "shibata", "ctyc"]),
    "田村真佑": ("田村真佑", ["真佑", "麻油", "真佑糖", "田村", "tamuramayu", "mayutamura", "mayutan", "mayu", "tczy"]),
    "筒井あやめ": ("筒井彩萌", ["筒井彩萌", "彩萌", "筒井", "咩咩", "tsutsuiayame", "ayametsutsui", "ayamen", "ayame", "tsutsui", "tjcm"]),
    "林瑠奈": ("林瑠奈", ["瑠奈", "林瑠奈", "hayashiruna", "runahayashi", "runa", "hayashi", "lln"]),
    "弓木奈于": ("弓木奈于", ["弓木", "奈于", "yumikinao", "naoyumiki", "yumiki", "gmny"]),
    # 五期生
    "五百城茉央": ("五百城茉央", ["五百城", "茉央", "小五", "iokimao", "maoioki", "ioki", "mao", "wbcmy"]),
    "池田瑛纱": ("池田瑛纱", ["瑛纱", "池田", "特蕾莎", "阿和搭档", "ikedateresa", "teresaikeda", "teresa", "terepan", "ikeda", "ctys"]),
    "一ノ濑美空": ("一之濑美空", ["一之濑美空", "美空", "一之濑", "一诺", "ichinosemiku", "mikuichinose", "miikyun", "ichinose", "yzlmk"]),
    "井上和": ("井上和", ["阿和", "和宝", "井上", "inouenagi", "nagiinoue", "nagi", "nyagi", "inoue", "jsh"]),
    "冈本姬奈": ("冈本姬奈", ["姬奈", "冈本", "okamotohina", "hinaokamoto", "okahina", "okamoto", "gbjn"]),
    "小川彩": ("小川彩", ["阿彩", "小彩", "小川", "ogawaaya", "ayaogawa", "aaya", "aya", "ogawa", "xcc"]),
    "奥田いろは": ("奥田伊吕波", ["奥田伊吕波", "伊吕波", "奥田", "okudairoha", "irohaokuda", "iroha", "okuda", "atylb"]),
    "川崎樱": ("川崎樱", ["川樱", "川崎", "樱糖", "kawasakisakura", "sakurakawasaki", "sakutan", "kawasaki", "cqy"]),
    "菅原咲月": ("菅原咲月", ["咲月", "菅原", "小吉", "sugawarasatsuki", "satsukisugawara", "satsuki", "shokichi", "sugawara", "jysy"]),
    "富里奈央": ("富里奈央", ["奈央", "富里", "熊熊", "tomisatonao", "naotomisato", "naonao", "tomisato", "flny"]),
    "中西アルノ": ("中西阿尔诺", ["中西阿尔诺", "阿尔诺", "中西", "nakanishiaruno", "arunonakanishi", "aruno", "nakanishi", "zxaen"]),
    # 六期生
    "爱宕心响": ("爱宕心响", ["爱宕", "心响", "atagokokone", "kokoneatago", "kokone", "atago", "adxx"]),
    "大越ひなの": ("大越雏乃", ["大越雏乃", "大越", "okoshihinano", "hinanookoshi", "okoshi", "dycn"]),
    "小津玲奈": ("小津玲奈", ["小津", "玲奈", "ozureina", "reinaozu", "ozu", "xzln"]),
    "海边朱莉": ("海边朱莉", ["海边", "朱莉", "kaibeakari", "akarikaibe", "akari", "kaibe", "hbzl"]),
    "川端晃菜": ("川端晃菜", ["川端", "晃菜", "kawabatahina", "hinakawabata", "kawabata", "cdhc"]),
    "铃木佑捺": ("铃木佑捺", ["佑捺", "suzukiyuuna", "yuunasuzuki", "yuuna", "lmyn"]),
    "濑户口心月": ("濑户口心月", ["濑户口", "心月", "setoguchimitsuki", "mitsukisetoguchi", "setoguchi", "shkxy"]),
    "长岛凛樱": ("长岛凛樱", ["长岛", "凛樱", "nagashimario", "rionagashima", "nagashima", "cdly"]),
    "增田三莉音": ("增田三莉音", ["三莉音", "增田", "masudamirine", "mirinemasuda", "mirine", "masuda", "ztsly"]),
    "森平丽心": ("森平丽心", ["森平", "丽心", "morihiraurumi", "urumimorihira", "urumi", "morihira", "splx"]),
    "矢田萌华": ("矢田萌华", ["矢田", "萌华", "yadamoeka", "moekayada", "moeka", "yada", "ytmh"]),
}


def normalize_text(text: str) -> str:
    """Normalize string for case-insensitive, space-insensitive, JP->SC fuzzy comparison."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).lower()
    s = s.translate(_JP_TO_SC_MAP)
    s = re.sub(r"[\s\u3000\-_·・.。()（）\[\]【】]+", "", s)
    return s


def lookup_builtin_meta(name_ja: str) -> tuple[str, list[str]]:
    norm_key = normalize_text(name_ja)
    if norm_key in BUILTIN_MEMBER_META:
        return BUILTIN_MEMBER_META[norm_key]
    # Fallback: auto-convert Japanese kanji to simplified Chinese
    auto_zh = re.sub(r"[\s\u3000]+", "", name_ja).translate(_JP_TO_SC_MAP)
    return auto_zh, []


def enrich_member(
    member: MemberInfo,
    custom_aliases: dict[str, list[str]] | None = None,
    starred_keys: set[str] | None = None,
) -> MemberInfo:
    """Populate Chinese display name, built-in + custom aliases, and starred flag."""
    zh_name, builtin_aliases = lookup_builtin_meta(member.name_ja)
    if not member.name_zh:
        member.name_zh = zh_name

    merged: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        v = val.strip()
        if not v:
            return
        k = v.lower()
        if k not in seen:
            seen.add(k)
            merged.append(v)

    _add(member.name_zh)
    for a in builtin_aliases:
        _add(a)
    if custom_aliases:
        for a in custom_aliases.get(member.member_key, []):
            _add(a)

    member.aliases = merged
    if starred_keys is not None:
        member.starred = member.member_key in starred_keys
    return member


@dataclass
class MemberMatch:
    member: MemberInfo
    score: int
    matched_term: str

    def to_dict(self) -> dict:
        return {
            "member": self.member.to_dict(),
            "score": self.score,
            "matched_term": self.matched_term,
        }


def _is_ordered_subsequence(needle: str, haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" for ch in text)


def search_members(
    query: str,
    members: list[MemberInfo],
    site_id: str | None = None,
    limit: int = 15,
) -> list[MemberMatch]:
    """
    Fuzzy search members by Chinese full name, Chinese short name/nickname,
    Japanese original name, romaji, or member_id. Higher score = stronger match.
    """
    q_raw = (query or "").strip()
    if site_id:
        members = [m for m in members if m.site_id == site_id]
    if not q_raw:
        return [MemberMatch(member=m, score=10, matched_term=m.name_zh or m.name_ja) for m in members[:limit]]

    q_norm = normalize_text(q_raw)
    if not q_norm:
        return []
    q_has_cjk = _has_cjk(q_norm)

    matches: list[MemberMatch] = []
    for m in members:
        best_score = 0
        best_term = ""

        # Exact member_id match only (avoid matching "1" to 20 members)
        if q_norm == normalize_text(m.member_id):
            best_score = 105
            best_term = m.member_id

        # Candidate terms with priority bonus
        candidates: list[tuple[str, int]] = [
            (m.name_zh, 20),
            (m.name_ja, 18),
        ]
        # Add given name / surname splits from Japanese name (e.g., "山下 瞳月" -> "山下", "瞳月")
        parts = re.split(r"[\s\u3000]+", m.name_ja.strip())
        if len(parts) >= 2:
            candidates.append((parts[-1], 14))  # Given name (high priority)
            candidates.append((parts[0], 10))   # Surname
        for alias in m.aliases:
            candidates.append((alias, 16))

        for term, bonus in candidates:
            t_norm = normalize_text(term)
            if not t_norm:
                continue
            score = 0
            if q_norm == t_norm:
                score = 100 + bonus
            elif t_norm.startswith(q_norm):
                score = 80 + bonus - min(len(t_norm) - len(q_norm), 10)
            elif q_norm in t_norm:
                score = 65 + bonus - min(len(t_norm) - len(q_norm), 15)
            elif len(t_norm) >= 2 and t_norm in q_norm:
                # e.g. user wrote "樱坂山下瞳月" or "小光酱"
                score = 55 + bonus
            elif (
                ((q_has_cjk and len(q_norm) >= 2) or len(q_norm) >= 3)
                and len(q_norm) <= len(t_norm)
                and _is_ordered_subsequence(q_norm, t_norm)
            ):
                # Ordered subsequence match (e.g., "山天" -> "山崎天", "shz" -> "shizuki")
                score = 40 + bonus

            if score > best_score:
                best_score = score
                best_term = term

        if best_score > 0:
            matches.append(MemberMatch(member=m, score=best_score, matched_term=best_term))

    matches.sort(key=lambda x: (-x.score, not x.member.starred, x.member.site_id, x.member.name_ja))
    return matches[:limit]


# Generation labels keyed by normalized compact name
MEMBER_GENERATION_MAP: dict[str, str] = {
    # 樱坂46
    **{k: "2期生" for k in ("远藤光莉", "大园玲", "大沼晶保", "幸阪茉里乃", "武元唯衣", "田村保乃", "藤吉夏铃", "增本绮良", "松田里奈", "森田ひかる", "守屋丽奈", "山崎天")},
    **{k: "3期生" for k in ("石森璃花", "远藤理子", "小田仓丽奈", "小岛凪纱", "谷口爱季", "中岛优月", "的野美青", "向井纯叶", "村井优", "村山美羽", "山下瞳月")},
    **{k: "4期生" for k in ("浅井恋乃未", "稻熊ひな", "胜又春", "佐藤爱樱", "中川智寻", "松本和子", "目黑阳色", "山川宇衣", "山田桃实")},
    # 日向坂46
    **{k: "2期生" for k in ("金村美玖", "小坂菜绪", "松田好花", "河田阳菜", "富田铃花")},
    **{k: "3期生" for k in ("上村ひなの", "高桥未来虹", "森本茉莉", "山口阳世")},
    **{k: "4期生" for k in ("石冢瑶季", "小西夏菜实", "清水理央", "正源司阳子", "竹内希来里", "平尾帆夏", "平冈海月", "藤嶌果步", "宫地すみれ", "山下叶留花", "渡边莉奈")},
    **{k: "5期生" for k in ("大田美月", "大野爱实", "片山纱希", "藏盛妃那乃", "坂井新奈", "佐藤优羽", "下田衣珠季", "高井俐香", "鹤崎仁香", "松尾樱")},
    "ポカ": "官方吉祥物",
    # 乃木坂46
    **{k: "3期生" for k in ("伊藤理々杏", "岩本莲加")},
    **{k: "4期生" for k in ("远藤さくら", "贺喜遥香", "金川纱耶", "黑见明香", "柴田柚菜", "田村真佑", "筒井あやめ", "林瑠奈", "弓木奈于")},
    **{k: "5期生" for k in ("五百城茉央", "池田瑛纱", "一ノ濑美空", "井上和", "冈本姬奈", "小川彩", "奥田いろは", "川崎樱", "菅原咲月", "富里奈央", "中西アルノ")},
    **{k: "6期生" for k in ("爱宕心响", "大越ひなの", "小津玲奈", "海边朱莉", "川端晃菜", "铃木佑捺", "濑户口心月", "长岛凛樱", "增田三莉音", "森平丽心", "矢田萌华")},
}


def get_member_generation(site_id: str, name_ja: str, name_zh: str = "") -> str:
    if site_id == "bokuao":
        return "1期生"
    for cand in (name_ja, name_zh):
        key = normalize_text(cand)
        if key in MEMBER_GENERATION_MAP:
            return MEMBER_GENERATION_MAP[key]
    return "其他/毕业"
