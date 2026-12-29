; сущности
(deftemplate category (slot name) (slot urgent) (slot soon) (slot prepare))  ; пороги в днях
(deftemplate deadline (slot id) (slot kind) (slot days) (slot expired (default FALSE)))
(deftemplate verdict (slot id) (slot level) (slot reason) (slot overloaded (default FALSE)))
(deftemplate event (slot id) (slot start) (slot end))  ; минуты
(deftemplate conflict (slot first) (slot second))

; настройки: меняются без правки правил
(deffacts settings
   (category (name lab)     (urgent 2) (soon 7)  (prepare 4))
   (category (name exam)    (urgent 5) (soon 14) (prepare 10))
   (category (name project) (urgent 5) (soon 14) (prepare 14))
   (category (name other)   (urgent 1) (soon 3)  (prepare 1)))

(defrule overdue
   (deadline (id ?i) (days ?d) (expired ?expired))
   (test (or (< ?d 0) (eq ?expired TRUE)))
   => (assert (verdict (id ?i) (level overdue) (reason "Срок прошёл"))))

(defrule urgent
   (deadline (id ?i) (kind ?k) (expired FALSE) (days ?d&:(>= ?d 0)))
   (category (name ?k) (urgent ?u&:(<= ?d ?u)))
   => (assert (verdict (id ?i) (level urgent) (reason (str-cat "Осталось не больше " ?u " дн.")))))

(defrule soon
   (deadline (id ?i) (kind ?k) (expired FALSE) (days ?d))
   (category (name ?k) (urgent ?u&:(> ?d ?u)) (soon ?s&:(<= ?d ?s)))
   => (assert (verdict (id ?i) (level soon) (reason (str-cat "Осталось не больше " ?s " дн.")))))

(defrule normal
   (deadline (id ?i) (kind ?k) (expired FALSE) (days ?d))
   (category (name ?k) (soon ?s&:(> ?d ?s)))
   => (assert (verdict (id ?i) (level normal) (reason "Время есть"))))

; цепочка: три дедлайна рядом повышают soon до urgent
(defrule overload
   (declare (salience -10))
   (deadline (id ?a) (days ?da))
   ?v <- (verdict (id ?a) (level soon))
   (exists
      (deadline (id ?b&:(<> ?b ?a)) (days ?db&:(<= (abs (- ?da ?db)) 2)))
      (deadline (id ?c&:(and (> ?c ?b) (<> ?c ?a))) (days ?dc&:(<= (abs (- ?da ?dc)) 2))))
   => (modify ?v (level urgent) (overloaded TRUE) (reason "Рядом ещё минимум два дедлайна")))

; события
(defrule overlap
   (event (id ?a) (start ?s1) (end ?e1))
   (event (id ?b&:(> ?b ?a)) (start ?s2&:(< ?s2 ?e1)) (end ?e2&:(> ?e2 ?s1)))
   => (assert (conflict (first ?a) (second ?b))))
