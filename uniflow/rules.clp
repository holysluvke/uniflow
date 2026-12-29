; сущности
(deftemplate category (slot name) (slot urgent) (slot soon) (slot prepare))  ; пороги в днях
(deftemplate deadline (slot id) (slot kind) (slot days) (slot expired (default FALSE)))
(deftemplate verdict (slot id) (slot level) (slot reason) (slot overloaded (default FALSE)))
(deftemplate event (slot id) (slot start) (slot end))  ; минуты
(deftemplate conflict (slot first) (slot second))

(deftemplate student (slot missed) (slot overdue))  ; % прогулов, просрочки
(deftemplate argument (slot step) (slot type))
(deftemplate weight (slot type) (slot points))
(deftemplate points (slot step) (slot value))
(deftemplate reply (slot rule) (slot phrase) (slot finished) (slot accepted))

; настройки: меняются без правки правил
(deffacts settings
   (category (name lab)     (urgent 2) (soon 7)  (prepare 4))
   (category (name exam)    (urgent 5) (soon 14) (prepare 10))
   (category (name project) (urgent 5) (soon 14) (prepare 14))
   (category (name other)   (urgent 1) (soon 3)  (prepare 1))
   (weight (type sick) (points 3))
   (weight (type done) (points 3))
   (weight (type promise) (points 2))
   (weight (type beg) (points 1))
   (weight (type unclear) (points 0)))

(defglobal ?*missed-limit* = 25  ?*base-need* = 5  ?*patience* = 6)

(deffunction total ()
   (bind ?sum 0)
   (do-for-all-facts ((?p points)) TRUE (bind ?sum (+ ?sum ?p:value)))
   ?sum)

(deffunction need (?overdue) (+ ?*base-need* (min ?overdue 3)))

; дедики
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

; приём: очки за доводы
(defrule new-argument
   (declare (salience 100))
   (argument (step ?s) (type ?t))
   (not (argument (type ?t) (step ?p&:(< ?p ?s))))
   (weight (type ?t) (points ?w))
   => (assert (points (step ?s) (value ?w))))

(defrule repeated-argument
   (declare (salience 100))
   (argument (step ?s) (type ?t))
   (exists (argument (type ?t) (step ?p&:(< ?p ?s))))
   => (assert (points (step ?s) (value -1))))

; реакция в течение приёма лабы. чем выше salience, тем раньше; ответ всегда один
(deffunction answer (?rule ?phrase ?finished ?accepted)
   (assert (reply (rule ?rule) (phrase ?phrase) (finished ?finished) (accepted ?accepted))))

(defrule truant
   (declare (salience 50))
   (student (missed ?m&:(> ?m ?*missed-limit*)))
   (not (reply))
   => (answer truant "Отвратительно" TRUE FALSE))

;   test проверяется один раз, при появлении фактов, поэтому ждём, пока посчитаны все очки
(defrule count-finished
   (declare (salience 90))   ; ниже правил с очками (100), выше реакций
   (argument)
   => (assert (counted)))

(defrule give-up
   (declare (salience 40))
   (counted)
   (student (overdue ?o))
   (test (>= (total) (need ?o)))
   (not (reply))
   => (answer give-up "Лаааадно, ничё не понял, принято" TRUE TRUE))

(defrule out-of-patience
   (declare (salience 35))
   (argument (step ?s&:(>= ?s ?*patience*)))
   (not (reply))
   => (answer out-of-patience "Так, друзья, у меня перерыв, быстро уходите, кыш-кыш!" TRUE FALSE))

; далее реакция только на последний довод
(defrule same-again
   (declare (salience 30))
   (argument (step ?s) (type ?t))
   (not (argument (step ?n&:(> ?n ?s))))
   (exists (argument (type ?t) (step ?p&:(< ?p ?s))))
   (not (reply))
   => (answer same-again "Ну вы меня обманываете, это фигня какая-то" FALSE FALSE))

(defrule first-words
   (declare (salience 20))
   (argument (step 1))
   (not (argument (step ?n&:(> ?n 1))))
   (not (reply))
   => (answer first-words "Так! Подождите!" FALSE FALSE))

(defrule by-type
   (argument (step ?s) (type ?t))
   (not (argument (step ?n&:(> ?n ?s))))
   (not (reply))
   =>
   (answer (sym-cat by- ?t)
      (switch ?t
         (case sick then "Да как??")
         (case done then "Что это за пакость такая, и зачем она нам нужна")
         (case promise then "Так, я чë-то не понял, вы как это сдавать собираетесь?")
         (case beg then "Отвратительно")
         (default "Ничё не понимаю...."))
      FALSE FALSE))
