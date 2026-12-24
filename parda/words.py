"""Word lists for names and addresses, used by names.py and vault.py."""

# The most usual Hindi words in English letters. None of them is a common name.
HINDI_WORDS = set("""hai hain tha thi the ho hoon hun hua hui hue ko ka ki ke kaa kee ne mein mai se pe par tak aur ya bhi hi toh to na
nahi nahin mat kya kyu kyun kyunki kaun kaunsa kaunsi kaunse kaise kaisa kaisi kahan kab kitna kitne kitni jo jab jaise jaisa agar lekin
magar phir fir abhi ab aaj kal parso roz sab sabhi sabse kuch koi bahut bohot zyada jyada thoda thodi thode accha acha achha acchi achhi
acche bura galat sahi theek thik pura poora naya nayi naye purana purani bada badi bade chhota chhoti chhote alag saath sath
mera meri mere mujhe mujhko main hum humein hamara hamari hamare tum tumhara tumhari tera teri tere aap aapka aapki aapke apna apni apne
uska uski uske usko use usne unka unki unke unko unhe unhone iska iski iske isko isne inka inki inko yeh ye woh wo wahi yahi yahan wahan
kar karo karu karun karna karne karke kare karega karegi karenge karte karti karta kiya kiye kijiye raha rahi rahe rahega gaya gayi gaye
gya jana jaana jaye jaega jayega jayegi jata jati jate aana aaya aayi aaye aaega aayega aa ja de do dena dedo diya diye deta lena lelo
liya liye leta batao bata batana bataiye bolo bola boli bolna bol kaho kaha kehna keh suno suna dekho dekha dekhna likho likh likhna
likhni likha padho padhna bhej bhejo bheja bhejna bhejni rakho rakhna mila mile mili milna milega chahiye chahta chahti sakta sakte
sakti hota hoti hote hoga hogi honge lag lagta lagti laga wala wali wale yaar bhai arre haan ji naam ghar paise paisa kaam baat din
baar pehle baad andar bahar upar neeche kiraya kirayedar makaan dukaan""".split())
# Those that are also English words, so they do not show that a text is Hindi.
ENGLISH_TOO = set("the to hi do use main par de din fir ho mat mere mile na se so ya ye bola jab lag sab wale".split())

# Never names on their own: tools and products that carry a person's name, and words the models mistook for one.
NOT_NAMES = HINDI_WORDS | set("""parda monday tuesday wednesday thursday friday saturday sunday january february march july august
september october november december bijli paani khana cheers regards thanks मालिक किराया रसीद नमूना शिकायत मकान दुकान पिता माता बेटी बेटा भाई बहन claude codex chatgpt gemini copilot siri alexa jenkins celery django haskell
maven sentry kafka oracle docker redis postgres python java perl elixir scala swift kotlin react angular vue
flask laravel pandas numpy excel word github gitlab jira slack notion figma vercel stripe diwali holi navami eid christmas easter
hi hey hello dear thanks regards sir madam mr mrs ms dr shri smt ji mam maam team user admin customer client manager boss mom dad
mayor guard doctor professor teacher principal president minister officer landlord tenant owner nurse driver uncle aunty
mummy papa didi bhaiya he she they him her his i you we it me my the a an and or to for from of in on at is pro free name none null true false
है हैं था थी थे का की के को से में ने और मैं मेरा मेरी मेरे आप आपका हम नहीं क्या यह वह ये वो जी पर कल मीटिंग नाम श्री श्रीमती""".split())
# A city on its own is not private.
CITIES = set("""agra ahmedabad amritsar bangalore bengaluru bhopal bhubaneswar chandigarh chennai coimbatore dehradun delhi faridabad
ghaziabad goa mohali panchkula gurgaon gurugram guwahati hyderabad indore jaipur jodhpur kanpur kochi kolkata lucknow ludhiana madurai mumbai mysore
mysuru nagpur nashik noida patna pune raipur ranchi surat thane udaipur vadodara varanasi vizag amsterdam bangkok barcelona beijing
berlin birmingham boston bristol brussels chicago copenhagen dallas denver dubai dublin edinburgh frankfurt geneva glasgow helsinki
houston istanbul karachi lahore leeds lisbon liverpool london madrid manchester melbourne miami milan moscow munich nairobi oslo
paris prague rome seattle seoul shanghai singapore stockholm toronto tokyo vancouver vienna warsaw zurich""".split())

# Fake names are put together from these. The results look like names but mean nothing, so putting the real ones back never
# hits a normal word.
FAKE_NAMES = ["""bre cor dal dov fen gav jor kel lor mav nev orv pel ral sov tav ulv vel wex yev zor bal cal del dor fal gor hal
hel jav kav kor lav lev mor nav nor rav rov sel tor var ven vor wen yal zav zel""".split(),
              "da de di do ka ke ko la le lo ma mi mo na ni no ra ri ro sa so ta to va vi vo".split(),
              "bek dorn dran kel lan lith mund nar ran rik sk th vane vik wyn zan brek dar dell fen grim karn lund mar rend tran vash zek".split()]
FAKE_HINDI_NAMES = ["वेल केल टोर नेव झोर डोव फेन जोर गैव लोर पेल ज़ेल".split(), "दा मी रो ला नो वी का सा डो रा".split(),
                    "रिक ज़ान विन डोर लिथ नार बेक मुंड वेन ड्रान".split()]
# Names that are also normal words. They are hidden only where the AI sees a person, or inside a full name.
ALSO_WORDS = set("""will mark may rose grace hope faith bill rob pat sue jack chase hunter mason cook baker miller smith carter cooper
fisher shepherd parker potter taylor turner walker king knight bishop pope young long short brown green gray grey black white wood
woods hill field ford lane stone banks brook rivers lake hall house church bell price rich best love joy angel summer autumn dawn
eve holly ivy lily daisy violet olive ginger pepper amber ruby julia ada jasper travis cassandra pascal pearl jade crystal robin jay drew art gene dean earl duke major
frank ernest victor max dick don guy ray sky penny patience chance case chuck gill page reed ward wells west north east cross
july april june august van von der del bin al el la le de da di du das dev raj raja rani ram asha kiran prakash jyoti maya lata
usha shanti roshni khushi chand suraj sagar badal kamal sona hira moti lal bal kala singh""".split())
# Words in an address that say nothing about where it is.
ADDRESS_WORDS = set("""flat house home building tower block wing floor room suite unit apartment apartments apt plot door shop office
no number phase stage sector ward cross main society residency enclave extension layout gali chowk park garden gardens estate near opp opposite
behind next to beside above below the of and at po box post pin zip code dist district taluk tehsil village city state india uk
usa north south east west new old upper lower first second third my is live""".split())
# "Church Road" is a real place although both words are normal, so the word before one of these is always hidden.
STREET_WORDS = set("""street st road rd lane ln avenue ave drive dr court ct close way square sq circle marg nagar colony vihar puram
boulevard blvd terrace crescent""".split())
